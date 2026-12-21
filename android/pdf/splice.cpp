#include <jni.h>
#include <qpdf/QPDF.hh>
#include <qpdf/QPDFPageDocumentHelper.hh>
#include <qpdf/QPDFWriter.hh>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <unistd.h>
#include <vector>

namespace {
using File = std::unique_ptr<FILE, decltype(&fclose)>;

File open_stream(int fd, const char* mode)
{
    int owned = dup(fd);
    if (owned < 0) throw std::runtime_error("dup");
    File file(fdopen(owned, mode), fclose);
    if (!file) {
        close(owned);
        throw std::runtime_error("fdopen");
    }
    if (fseeko(file.get(), 0, SEEK_SET)) throw std::runtime_error("seek");
    return file;
}
} // namespace

// Runs only in Android's unprivileged isolated PDF service. No paths or credentials cross IPC.
extern "C" JNIEXPORT jboolean JNICALL Java_app_ccbuffet_mobile_PdfSplicer_merge(
    JNIEnv* env, jobject, jint source, jint replacements, jint output, jint expected, jintArray pages)
{
    try {
        const jsize count = env->GetArrayLength(pages);
        if (count < 1 || count > expected) return JNI_FALSE;
        std::vector<jint> indices(count);
        env->GetIntArrayRegion(pages, 0, count, indices.data());
        if (env->ExceptionCheck()) return JNI_FALSE;
        int previous = -1;
        for (int i : indices) {
            if (i <= previous || i >= expected) return JNI_FALSE;
            previous = i;
        }
        auto src = open_stream(source, "rb");
        auto selected = open_stream(replacements, "rb");
        auto target = open_stream(output, "wb");
        QPDF original, translated;
        original.setSuppressWarnings(true);
        translated.setSuppressWarnings(true);
        original.processFile("original", src.get(), false);
        translated.processFile("translated", selected.get(), false);
        QPDFPageDocumentHelper book(original);
        auto old_pages = book.getAllPages();
        auto new_pages = QPDFPageDocumentHelper(translated).getAllPages();
        if (old_pages.size() != static_cast<size_t>(expected) || new_pages.size() != indices.size())
            return JNI_FALSE;
        for (size_t p = 0; p < indices.size(); ++p) {
            const auto& at = old_pages.at(indices[p]);
            book.addPageAt(new_pages.at(p), true, at);
            book.removePage(at);
        }
        QPDFWriter writer(original, "output", target.get(), false);
        writer.setDecodeLevel(qpdf_dl_none);
        writer.setCompressStreams(false);
        writer.write();
        return fflush(target.get()) == 0 && !ferror(target.get()) ? JNI_TRUE : JNI_FALSE;
    } catch (...) {
        // Never expose source document text or internal exception details through Binder or logs.
        return JNI_FALSE;
    }
}
