"""Static plan validation.

No tool is executed here and no reference value is resolved. The validator
checks only structural correctness, permissions, reference paths and policies.
"""

import re
from typing import Any, Dict, List, Optional, Tuple, Type, Union, get_args, get_origin

from pydantic import BaseModel

from app.config import settings
from app.error_policy import validate_policies
from app.models import ArgRef, Plan, PlanStep, User
from app.tools import TOOL_SPECS, allowed_tools


class PlanValidationError(ValueError):
    def __init__(self, errors: List[str]) -> None:
        self.errors = errors
        super().__init__("；".join(errors))


_TOKEN_RE = re.compile(r"\.?([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+|\*)\])?")
_DOT_INDEX_RE = re.compile(r"\.(\d+)(?=\.|$)")


def normalize_ref_path(path: str, step_id: str = "") -> str:
    value = path.strip()
    if value.startswith("$"):
        value = value[1:]
    if step_id and value.startswith(step_id + "."):
        value = value[len(step_id) + 1 :]
    return _DOT_INDEX_RE.sub(r"[\1]", value)


def validate_plan(plan: Plan, user: User) -> None:
    errors: List[str] = []
    if not plan.steps:
        errors.append("计划至少需要一个步骤")
    if len(plan.steps) > settings.max_tool_calls:
        errors.append(
            "计划步骤数 {} 超过上限 {}".format(
                len(plan.steps), settings.max_tool_calls
            )
        )

    allowed = set(allowed_tools(user))
    seen_ids = set()
    write_indices: List[int] = []

    for index, step in enumerate(plan.steps):
        if not step.id:
            errors.append("步骤 id 不能为空")
        elif step.id in seen_ids:
            errors.append("步骤 id 重复：{}".format(step.id))
        seen_ids.add(step.id)

        spec = TOOL_SPECS.get(step.tool)
        if not spec:
            errors.append("未知工具：{}".format(step.tool))
            continue
        if step.tool not in allowed:
            errors.append("当前角色无权调用工具：{}".format(step.tool))
        if not spec.get("read_only"):
            write_indices.append(index)

    if len(write_indices) > 1:
        errors.append("一个计划最多只能有一个写操作")
    if write_indices and write_indices[-1] != len(plan.steps) - 1:
        errors.append("写操作必须是最后一步")

    for index, step in enumerate(plan.steps):
        spec = TOOL_SPECS.get(step.tool)
        if not spec:
            continue
        input_model: Type[BaseModel] = spec["input_model"]

        for field_name, field in input_model.model_fields.items():
            if field.is_required() and field_name not in step.args:
                errors.append(
                    "步骤 {} 缺少必填参数 {}".format(step.id, field_name)
                )

        for arg_name, arg in step.args.items():
            if arg_name not in input_model.model_fields:
                errors.append(
                    "步骤 {} 包含未知参数 {}".format(step.id, arg_name)
                )
                continue
            if getattr(arg, "kind", None) != "ref":
                continue
            if arg.step not in seen_ids:
                errors.append(
                    "步骤 {} 引用了不存在的步骤 {}".format(step.id, arg.step)
                )
                continue
            source_index = next(
                (i for i, item in enumerate(plan.steps) if item.id == arg.step),
                -1,
            )
            if source_index >= index:
                errors.append(
                    "步骤 {} 只能引用更早的步骤，不能引用 {}".format(
                        step.id, arg.step
                    )
                )
                continue
            source_spec = TOOL_SPECS.get(plan.steps[source_index].tool)
            if not source_spec:
                continue
            if not source_spec.get("read_only"):
                errors.append(
                    "步骤 {} 不能引用写操作步骤 {}".format(step.id, arg.step)
                )
                continue
            try:
                source_output_schema = (
                    source_spec["output_model"].model_json_schema()
                )
                leaf_schema, leaf_is_list = _resolve_path(
                    source_output_schema, arg.path, arg.step
                )
                _check_type_compat(
                    input_model,
                    arg_name,
                    arg,
                    leaf_schema,
                    leaf_is_list,
                )
            except ValueError as exc:
                errors.append("步骤 {} 引用不合法：{}".format(step.id, exc))

    try:
        validate_policies(plan)
    except ValueError as exc:
        errors.append(str(exc))

    if errors:
        raise PlanValidationError(errors)


def _resolve_schema(schema: Dict[str, Any], root: Dict[str, Any]) -> Dict[str, Any]:
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError("不支持的 schema 引用：{}".format(ref))
        name = ref.split("/")[-1]
        return root.get("$defs", {}).get(name, {})
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list):
            for option in options:
                if option.get("type") == "null":
                    continue
                return _resolve_schema(option, root)
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for option in schema["allOf"]:
            merged.update(_resolve_schema(option, root))
        return merged
    return schema


def _resolve_path(
    schema: Dict[str, Any], path: str, step_id: str = ""
) -> Tuple[Dict[str, Any], bool]:
    path = normalize_ref_path(path, step_id)
    root = schema
    current = _resolve_schema(schema, root)
    saw_wildcard = False
    last_is_array = False
    position = 0
    for match in _TOKEN_RE.finditer(path):
        if match.start() != position:
            raise ValueError("路径语法错误：{}".format(path))
        position = match.end()
        name, index = match.group(1), match.group(2)
        if current.get("type") == "array":
            current = _resolve_schema(current.get("items", {}), root)
            saw_wildcard = True
        properties = current.get("properties", {})
        if name not in properties:
            raise ValueError("输出字段不存在：{}".format(name))
        current = _resolve_schema(properties[name], root)
        last_is_array = current.get("type") == "array"
        if index is not None:
            if current.get("type") != "array":
                raise ValueError("字段 {} 不是列表，不能使用下标".format(name))
            current = _resolve_schema(current.get("items", {}), root)
            last_is_array = False
            if index == "*":
                saw_wildcard = True
    if position != len(path):
        raise ValueError("路径语法错误：{}".format(path))
    return current, saw_wildcard or last_is_array


def _unwrap_optional(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin is Union:
        args = [item for item in get_args(annotation) if item is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _check_type_compat(
    input_model: Type[BaseModel],
    arg_name: str,
    arg: ArgRef,
    leaf_schema: Dict[str, Any],
    leaf_is_list: bool,
) -> None:
    target = _unwrap_optional(input_model.model_fields[arg_name].annotation)
    target_origin = get_origin(target)
    if arg.select == "all":
        if target_origin not in (list, List):
            raise ValueError("select=all 时目标参数必须是列表")
        target = _unwrap_optional(get_args(target)[0]) if get_args(target) else Any

    leaf_type = leaf_schema.get("type")
    if leaf_is_list and arg.select != "all":
        # path ends at a list; select unique/first picks one element
        leaf_type = (leaf_schema.get("items") or {}).get("type")

    if target is Any or leaf_type is None:
        return
    allowed = {
        str: {"string"},
        int: {"integer"},
        float: {"number", "integer"},
        bool: {"boolean"},
        list: {"array"},
        dict: {"object"},
    }
    expected = allowed.get(target)
    if expected and leaf_type not in expected:
        raise ValueError(
            "引用类型不匹配：目标 {} 期望 {}，实际 {}".format(
                arg_name, expected, leaf_type
            )
        )
