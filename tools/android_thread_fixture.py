"""Regenerate the offline Android test graph. This file is never loaded by a release build."""
from pathlib import Path

import onnx
from onnx import TensorProto, helper
import onnxruntime as ort

DEST = Path(__file__).resolve().parents[1] / ".tools/android/kit/qa/test-thread-scale.ort"


def make(path=DEST):
    def tensor(name):
        return helper.make_tensor_value_info(name, TensorProto.FLOAT, [16])

    graph = helper.make_graph(
        [helper.make_node("Mul", ["x", "y"], ["z"])],
        "thread_scale", [tensor("x"), tensor("y")], [tensor("z")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)], ir_version=8)
    onnx.checker.check_model(model)
    path.parent.mkdir(parents=True, exist_ok=True)
    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    options.add_session_config_entry("session.save_model_format", "ORT")
    options.optimized_model_filepath = str(path)
    options.intra_op_num_threads = 1
    ort.InferenceSession(model.SerializeToString(), options, providers=["CPUExecutionProvider"])


if __name__ == "__main__":
    make()
