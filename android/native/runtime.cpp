// Native Android implementations of the two narrow interfaces used by ink.
#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <onnxruntime_cxx_api.h>
#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_MULTIPLE_MASTERS_H
#include <hb.h>
#include <hb-ot.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#if defined(__aarch64__)
#include <arm_acle.h>
#elif defined(__x86_64__)
#include <xmmintrin.h>
#endif
#include <cstring>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace py = pybind11;
using u8 = unsigned char;

namespace {
struct Mapping {
    void* ptr = MAP_FAILED;
    size_t size = 0;

    explicit Mapping(const std::string& path) {
        const int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) throw std::runtime_error("无法打开本地模型");
        struct stat st{};
        if (fstat(fd, &st) == 0 && st.st_size > 0) {
            size = static_cast<size_t>(st.st_size);
            ptr = mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0);
        }
        close(fd);
        if (ptr == MAP_FAILED) throw std::runtime_error("无法映射本地模型，请检查存储空间");
    }
    Mapping(const Mapping&) = delete;
    ~Mapping() { if (ptr != MAP_FAILED) munmap(ptr, size); }
};

Ort::Env& environment() {
    static Ort::Env env(ORT_LOGGING_LEVEL_ERROR, "ccbuffet");
    return env;
}

// ONNX Runtime configures its own workers, but jobs and reused sessions
// can enter from different Python threads. Apply the same denormal policy
// to the calling thread for the duration of the ORT call only.
class InferenceFloatMode final {
#if defined(__aarch64__)
    const uint64_t saved = __arm_rsr64("fpcr");
    static constexpr uint64_t flush = uint64_t{1} << 24; // FPCR.FZ
#elif defined(__x86_64__)
    const unsigned saved = _mm_getcsr();
    static constexpr unsigned flush = (1u << 15) | (1u << 6); // MXCSR.FTZ and DAZ
#endif
public:
    InferenceFloatMode() noexcept {
#if defined(__aarch64__)
        __arm_wsr64("fpcr", saved | flush);
#elif defined(__x86_64__)
        _mm_setcsr(saved | flush);
#endif
    }

    ~InferenceFloatMode() noexcept {
#if defined(__aarch64__)
        __arm_wsr64("fpcr", saved);
#elif defined(__x86_64__)
        _mm_setcsr(saved);
#endif
    }
    InferenceFloatMode(const InferenceFloatMode&) = delete;
    InferenceFloatMode& operator=(const InferenceFloatMode&) = delete;
};

struct Session {
    // These must outlive the session. Their declaration order is intentional.
    Mapping weights;
    Ort::Session session{nullptr};
    Ort::MemoryInfo memory = Ort::MemoryInfo::CreateCpu(OrtDeviceAllocator, OrtMemTypeDefault);
    std::vector<Ort::AllocatedStringPtr> names;
    std::vector<const char*> inputs, outputs;

    Session(const std::string& path, int threads, bool pattern = false) : weights(path) {
        Ort::SessionOptions opts;
        opts.SetIntraOpNumThreads(std::clamp(threads, 1, 4));
        opts.SetInterOpNumThreads(1);
        opts.DisableCpuMemArena();
        // A memory pattern records buffer offsets for repeated shapes. The
        // intermediate storage still belongs to a single Run. Keep the CPU
        // arena disabled so it cannot hold on to the largest page indefinitely.
        if (pattern) opts.EnableMemPattern();
        else opts.DisableMemPattern();
        opts.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
        opts.AddConfigEntry("session.load_model_format", "ORT");
        opts.AddConfigEntry("session.use_ort_model_bytes_directly", "1");
        opts.AddConfigEntry("session.use_ort_model_bytes_for_initializers", "1");
        opts.AddConfigEntry("session.intra_op.allow_spinning", "0");
        opts.AddConfigEntry("session.set_denormal_as_zero", "1");
        // Avoid retaining a second copy of the large language encoder weights.
        if (weights.size > 250u * 1024 * 1024) opts.AddConfigEntry("session.disable_prepacking", "1");
        {
            InferenceFloatMode mode;
            session = Ort::Session(environment(), weights.ptr, weights.size, opts);
        }
        Ort::AllocatorWithDefaultOptions alloc;
        for (size_t i = 0; i < session.GetInputCount(); ++i) {
            names.emplace_back(session.GetInputNameAllocated(i, alloc));
            inputs.push_back(names.back().get());
        }
        for (size_t i = 0; i < session.GetOutputCount(); ++i) {
            names.emplace_back(session.GetOutputNameAllocated(i, alloc));
            outputs.push_back(names.back().get());
        }
    }

    py::list run(const py::args& args) {
        if (args.size() != inputs.size()) throw py::value_error("模型输入数量有误");
        std::vector<Ort::Value> values;
        for (const auto& arg : args) {
            auto array = py::cast<py::array>(arg);
            if ((array.flags() & py::array::c_style) == 0) throw py::value_error("模型输入必须连续");
            auto v = array.request();
            const std::vector<int64_t> shape(v.shape.begin(), v.shape.end());
            ONNXTensorElementDataType type;
            if (array.dtype().is(py::dtype::of<float>())) type = ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT;
            else if (array.dtype().is(py::dtype::of<int64_t>())) type = ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64;
            else throw py::value_error("模型输入精度有误");
            values.push_back(Ort::Value::CreateTensor(memory, v.ptr, array.nbytes(),
                                                      shape.data(), shape.size(), type));
        }
        std::vector<Ort::Value> result;
        {
            py::gil_scoped_release release;
            InferenceFloatMode mode;
            result = session.Run(Ort::RunOptions{nullptr}, inputs.data(), values.data(), values.size(),
                                 outputs.data(), outputs.size());
        }
        py::list out;
        for (auto& tensor : result) {
            auto info = tensor.GetTensorTypeAndShapeInfo();
            auto shape = info.GetShape();
            py::dtype dtype;
            switch (info.GetElementType()) {
                case ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT: dtype = py::dtype::of<float>(); break;
                case ONNX_TENSOR_ELEMENT_DATA_TYPE_UINT8: dtype = py::dtype::of<u8>(); break;
                case ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64: dtype = py::dtype::of<int64_t>(); break;
                case ONNX_TENSOR_ELEMENT_DATA_TYPE_INT32: dtype = py::dtype::of<int32_t>(); break;
                default: throw py::value_error("不支持的模型输出格式");
            }
            py::array buffer(dtype, shape);
            std::memcpy(buffer.mutable_data(), tensor.GetTensorRawData(), buffer.nbytes());
            out.append(buffer);
        }
        return out;
    }
};

struct Stamp {
    int x, y, w, h;
    std::vector<u8> gray;
};

class Face {
    FT_Library library = nullptr;
    FT_Face face = nullptr;
    hb_font_t* font = nullptr;
    int lastWeight = -1;

public:
    explicit Face(const std::string& path) {
        if (FT_Init_FreeType(&library)) throw std::runtime_error("无法初始化字形引擎");
        if (FT_New_Face(library, path.c_str(), 0, &face)) {
            FT_Done_FreeType(library);
            throw std::runtime_error("无法打开字库");
        }
        hb_blob_t* blob = hb_blob_create_from_file(path.c_str());
        hb_face_t* typeface = hb_face_create(blob, 0);
        font = hb_font_create(typeface);
        hb_ot_font_set_funcs(font);
        hb_face_destroy(typeface);
        hb_blob_destroy(blob);
    }
    Face(const Face&) = delete;
    ~Face() {
        hb_font_destroy(font);
        FT_Done_Face(face);
        FT_Done_FreeType(library);
    }
    void size(int px, int weight) {
        if (FT_HAS_MULTIPLE_MASTERS(face) && weight != lastWeight) {
            FT_Fixed coord = std::clamp(weight, 1, 1000) * 65536;
            FT_Set_Var_Design_Coordinates(face, 1, &coord);
            hb_variation_t var = {HB_TAG('w','g','h','t'), static_cast<float>(weight)};
            hb_font_set_variations(font, &var, 1);
            lastWeight = weight;
        }
        if (px < 1 || px > 512 || FT_Set_Pixel_Sizes(face, 0, px))
            throw py::value_error("字号无效");
        hb_font_set_scale(font, px * 64, px * 64);
    }
    py::tuple draw(const std::string& text, bool vertical, int) {
        std::unique_ptr<hb_buffer_t, decltype(&hb_buffer_destroy)> buf(hb_buffer_create(), hb_buffer_destroy);
        hb_buffer_add_utf8(buf.get(), text.data(), text.size(), 0, text.size());
        hb_buffer_guess_segment_properties(buf.get());
        hb_buffer_set_direction(buf.get(), vertical ? HB_DIRECTION_TTB : HB_DIRECTION_LTR);
        hb_buffer_set_language(buf.get(), hb_language_from_string("zh-hans", -1));
        hb_feature_t features[2] = {};
        hb_feature_from_string(vertical ? "vert=1" : "vert=0", -1, &features[0]);
        hb_feature_from_string(vertical ? "kern=0" : "kern=1", -1, &features[1]);
        hb_shape(font, buf.get(), features, 2);
        unsigned n = 0;
        auto infos = hb_buffer_get_glyph_infos(buf.get(), &n);
        auto pos = hb_buffer_get_glyph_positions(buf.get(), &n);
        int x = 0, y = 0, l = 0, t = 0, r = 1, b = 1;
        bool missing = false;
        std::vector<Stamp> stamps;
        for (unsigned i = 0; i < n; ++i) {
            missing |= infos[i].codepoint == 0;
            if (FT_Load_Glyph(face, infos[i].codepoint, FT_LOAD_RENDER | FT_LOAD_NO_HINTING))
                throw py::value_error("字形渲染失败");
            auto g = face->glyph;
            auto& bitmap = g->bitmap;
            if (bitmap.width && bitmap.rows) {
                int dx = std::lrint((x + pos[i].x_offset) / 64.0) + g->bitmap_left;
                int dy = std::lrint((y - pos[i].y_offset) / 64.0) - g->bitmap_top;
                int w = bitmap.width, h = bitmap.rows;
                if (stamps.empty()) { l = dx; t = dy; r = dx + w; b = dy + h; }
                l = std::min(l, dx); t = std::min(t, dy);
                r = std::max(r, dx + w); b = std::max(b, dy + h);
                Stamp stamp{dx, dy, w, h, std::vector<u8>(w * h)};
                for (int j = 0; j < h; ++j)
                    std::memcpy(stamp.gray.data() + j * w, bitmap.buffer + j * bitmap.pitch, w);
                stamps.emplace_back(std::move(stamp));
            }
            x += pos[i].x_advance;
            y -= pos[i].y_advance;
        }
        if (int64_t(r - l) * (b - t) > 32000000) throw py::value_error("文字区域过大");
        py::array_t<u8> ink({b - t, r - l});
        std::memset(ink.mutable_data(), 0, ink.nbytes());
        for (const auto& stamp : stamps) {
            for (int j = 0; j < stamp.h; ++j) {
                auto dst = ink.mutable_data() + (stamp.y - t + j) * (r - l) + stamp.x - l;
                auto src = stamp.gray.data() + j * stamp.w;
                for (int k = 0; k < stamp.w; ++k) dst[k] = std::max(dst[k], src[k]);
            }
        }
        return py::make_tuple(ink, missing);
    }
};
}  // namespace

PYBIND11_MODULE(ccruntime, m) {
    py::class_<Session>(m, "Session")
        .def(py::init<const std::string&, int, bool>(), py::arg("path"), py::arg("threads"),
             py::arg("memory_pattern") = false, py::call_guard<py::gil_scoped_release>())
        .def("run", &Session::run);
    py::class_<Face>(m, "Face")
        .def(py::init<const std::string&>()).def("size", &Face::size).def("draw", &Face::draw);
}
