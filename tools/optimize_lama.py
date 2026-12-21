"""Build-time only. Preserve LaMa's fixed 512x512, batch-one contract on CPU and DirectML."""

from __future__ import annotations

import tempfile
from pathlib import Path

import onnx
import onnxruntime as ort
from onnx import TensorProto, helper


def lower_fourier(model):
    """Replace rank-5 broadcast matrix-vector products by one rank-2 product each.

    W @ x for every column x is equivalent to rows(x) @ transpose(W).
    Neither on-disk upstream weights nor the model's inpainting rule are changed.
    """
    graph = model.graph
    typed = onnx.shape_inference.infer_shapes(model).graph
    shapes = {t.name: [v.dim_value for v in t.type.tensor_type.shape.dim] for t in typed.value_info}
    shapes.update({t.name: list(t.dims) for t in graph.initializer})
    nodes = []
    lowered = 0
    graph.initializer.extend(
        [
            helper.make_tensor("moyi_rows", TensorProto.INT64, [2], [-1, 64]),
            helper.make_tensor("moyi_columns", TensorProto.INT64, [5], [1, 192, 33, 64, 1]),
        ]
    )
    for node in graph.node:
        if node.op_type == "Einsum" and node.attribute[0].s == b"ij,jk->ik":
            nodes.append(helper.make_node("MatMul", node.input, node.output, name=node.name))
        elif node.op_type == "MatMul" and shapes[node.input[1]] == [1, 192, 33, 64, 1]:
            w, x = node.input
            assert shapes[w] == [64, 64]
            name = f"moyi_dft_{lowered}"
            nodes.extend(
                [
                    helper.make_node("Reshape", [x, "moyi_rows"], [name + "_x"]),
                    helper.make_node("Gemm", [name + "_x", w], [name + "_y"], transB=1),
                    helper.make_node("Reshape", [name + "_y", "moyi_columns"], node.output),
                ]
            )
            lowered += 1
        else:
            nodes.append(node)
    if lowered != 144:
        raise ValueError("Unexpected LaMa graph, revalidate before updating the upstream model")
    del graph.node[:]
    graph.node.extend(nodes)
    # The Fourier basis repeats 36 times. Store it once, losslessly.
    seen = {}
    replacements = {}
    keep = []
    for tensor in graph.initializer:
        if len(tensor.dims) == 2 and tensor.raw_data and "/convg2g/fu/" in tensor.name:
            key = (tensor.data_type, tuple(tensor.dims), tensor.raw_data)
            if key in seen:
                replacements[tensor.name] = seen[key]
                continue
            seen[key] = tensor.name
        keep.append(tensor)
    for node in graph.node:
        for index, name in enumerate(node.input):
            if name in replacements:
                node.input[index] = replacements[name]
    del graph.initializer[:]
    graph.initializer.extend(keep)
    onnx.checker.check_model(model)
    return model.SerializeToString()


def optimize(path):
    """Constant fold shape/DFT computations without device-specific operators."""
    with tempfile.TemporaryDirectory() as tmp:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        opts.log_severity_level = 3
        opts.add_free_dimension_override_by_name("batch", 1)
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        opts.optimized_model_filepath = str(Path(tmp) / "batch1.onnx")
        ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        return lower_fourier(onnx.load(opts.optimized_model_filepath))
