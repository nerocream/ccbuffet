"""Build-time-only exact dependency transformations for the shipped Android OCR graphs."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

import onnx
from onnx import TensorProto, helper


def prune_detector(path):
    """Drop the unused line probability head. Keep both boxes and the full erase mask."""
    model = onnx.load(path)
    graph = model.graph
    if [o.name for o in graph.output] != ["blk", "seg", "det"]:
        raise ValueError("Unexpected CTD output set")
    required = {"blk", "seg"}
    for i in range(len(graph.node) - 1, -1, -1):
        node = graph.node[i]
        if required.isdisjoint(node.output):
            del graph.node[i]
        else:
            required.update(node.input)
    del graph.output[2]
    for table in (graph.initializer, graph.value_info):
        for i in range(len(table) - 1, -1, -1):
            if table[i].name not in required:
                del table[i]
    if len(graph.node) != 339:
        raise ValueError("Detector graph changed. Revalidate its outputs before packaging.")
    onnx.checker.check_model(model)
    return model.SerializeToString()


def _image_projections(graph):
    """Select precisely the four linear maps of the *image* in the two decoder layers."""
    if [node.name for node in graph.input] != ["input_ids", "encoder_hidden_states"]:
        raise ValueError("Unexpected recognizer inputs")
    source = graph.input[1].name
    by_name = {node.name: node for node in graph.node}
    readers = defaultdict(set)
    for node in graph.node:
        for key in node.input:
            readers[key].add(node.name)
    table = {t.name: t for t in graph.initializer}
    projections = []
    for layer in (0, 1):
        for kind in ("key", "value"):
            base = f"/decoder/bert/encoder/layer.{layer}/crossattention/self/{kind}/"
            mm, add = by_name[base + "MatMul"], by_name[base + "Add"]
            weight, bias = table[mm.input[1]], table[add.input[0]]
            if (mm.op_type != "MatMul" or add.op_type != "Add" or mm.input[0] != source
                    or list(weight.dims) != [768, 768] or list(bias.dims) != [768]
                    or add.input[1] != mm.output[0] or readers[mm.output[0]] != {add.name}
                    or readers[weight.name] != {mm.name} or readers[bias.name] != {add.name}):
                raise ValueError("Unexpected image projection dependency")
            projections.append((mm, add, weight, bias))
    remaining = readers[source] - {p[0].name for p in projections}
    if len(remaining) != 2 or any(by_name[x].op_type != "Shape" for x in remaining):
        raise ValueError("Cannot replace the image state used by this decoder")
    return projections


def image_memory(path):
    """Project the image into both cross-attention layers once, independently of the tokens."""
    model = onnx.load(path)
    g = model.graph
    parts = _image_projections(g)
    source = deepcopy(g.input[1])
    weights, nodes, outputs = [], [], []
    for mm, add, weight, bias in parts:
        weights.extend((weight, bias))
        nodes.extend((mm, add))
        outputs.append(helper.make_tensor_value_info(
            add.output[0], TensorProto.FLOAT, ["batch_size", "encoder_sequence_length", 768]))
    model.graph.CopyFrom(helper.make_graph(nodes, "image-memory", [source], outputs, weights))
    onnx.checker.check_model(model)
    return model.SerializeToString()


def text_decoder(raw):
    """Consume image projections in their original order. Keep all token history."""
    model = onnx.load_model_from_string(raw)
    graph = model.graph
    projections = _image_projections(graph)
    remove_nodes = {n.name for pair in projections for n in pair[:2]}
    remove_constants = {t.name for pair in projections for t in pair[2:]}
    old = graph.input[1].name
    del graph.input[1]
    for _, add, _, _ in projections:
        graph.input.append(helper.make_tensor_value_info(
            add.output[0], TensorProto.FLOAT, ["batch_size", "encoder_sequence_length", 768]))
    # The old state was also used for the batch and sequence dimensions. Both
    # dimensions are exactly preserved by each 768 -> 768 linear map.
    for i in range(len(graph.node) - 1, -1, -1):
        node = graph.node[i]
        if node.name in remove_nodes:
            del graph.node[i]
        elif node.op_type == "Shape" and node.input[0] == old:
            node.input[0] = graph.input[1].name
    for i in range(len(graph.initializer) - 1, -1, -1):
        if graph.initializer[i].name in remove_constants:
            del graph.initializer[i]
    _tied_output(graph)
    onnx.checker.check_model(model)
    return model.SerializeToString()


def _tied_output(graph):
    """Move the transpose of the immutable token table out of the character loop."""
    table = next(t for t in graph.initializer if t.name.endswith(".word_embeddings.weight"))
    transpose, product = graph.node[0], graph.node[-2]
    if (list(table.dims) != [6144, 768] or transpose.op_type != "Transpose"
            or transpose.input[0] != table.name or list(transpose.attribute[0].ints) != [1, 0]
            or product.op_type != "MatMul" or product.input[1] != transpose.output[0]
            or sum(transpose.output[0] in n.input for n in graph.node) != 1):
        raise ValueError("Unexpected tied classifier")
    graph.input.append(helper.make_tensor_value_info(transpose.output[0], TensorProto.FLOAT, [768, 6144]))
    del graph.node[0]
