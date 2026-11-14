"""Bounded, server-advertised choices and session-only configuration patches."""
import re

from i18n import t
from protocol import ProtocolError

FIELDS = ("model", "thinking", "permission_mode")
PERMISSIONS = ("manual", "yolo", "auto")
MAX_MODELS = 128


def value_string(value, limit=256):
    if not isinstance(value, str) or not 0 < len(value) <= limit or re.search(r"[\x00-\x1f\x7f]", value):
        raise ProtocolError(t("会话配置格式不兼容"))
    return value


def config_patch(value):
    if not isinstance(value, dict) or set(value) - set(FIELDS):
        raise ProtocolError(t("会话配置字段不支持"))
    result = {key: value_string(item, 256 if key == "model" else 64) for key, item in value.items()}
    if "permission_mode" in result and result["permission_mode"] not in PERMISSIONS:
        raise ProtocolError(t("远端权限模式不支持"))
    return result


def status_values(status):
    if not isinstance(status, dict):
        raise ProtocolError(t("会话配置格式不兼容"))
    return config_patch(dict(model=status.get("model"), thinking=status.get("thinking_level"),
                             permission_mode=status.get("permission")))


def options_data(catalog, defaults, status=None):
    if (not isinstance(catalog, dict) or not isinstance(catalog.get("items"), list)
            or not isinstance(defaults, dict)):
        raise ProtocolError(t("远端模型列表格式不兼容"))
    if not 0 < len(catalog["items"]) <= MAX_MODELS:
        raise ProtocolError(t("远端模型列表为空或超过容量，请在电脑端检查"))
    models = []
    for item in catalog["items"]:
        if not isinstance(item, dict):
            raise ProtocolError(t("远端模型列表格式不兼容"))
        identifier = value_string(item.get("model"))
        capabilities = item.get("capabilities") or []
        efforts = item.get("support_efforts") or []
        if (not isinstance(capabilities, list) or not isinstance(efforts, list)
                or len(capabilities) > 64 or len(efforts) > 16):
            raise ProtocolError(t("模型思考选项格式不兼容"))
        efforts = list(dict.fromkeys(value_string(v, 64) for v in efforts))
        always = "always_thinking" in capabilities
        if not always and "thinking" not in capabilities:
            choices, default = ["off"], "off"
        else:
            choices = efforts or ["on"]
            default = item.get("default_effort")
            if default not in choices:
                default = choices[len(choices) // 2]
            if not always and "off" not in choices:
                choices = ["off"] + choices
        models.append(dict(id=identifier, label=value_string(item.get("display_name") or identifier),
                           efforts=choices, default=default))
    if len({m["id"] for m in models}) != len(models):
        raise ProtocolError(t("远端模型列表含重复标识"))
    if status is not None:
        values = status_values(status)
        current = next((m for m in models if m["id"] == values["model"]), None)
        if current is None:
            # An existing session may use a retired alias. Preserve it unless
            # the user changes model; never silently replace remote settings.
            models.insert(0, dict(id=values["model"], label=values["model"],
                                 efforts=[values["thinking"]], default=values["thinking"]))
        elif values["thinking"] not in current["efforts"]:
            current["efforts"] = [values["thinking"]] + current["efforts"]
    else:
        model = next((m for m in models if m["id"] == defaults.get("default_model")), models[0])
        thinking = defaults.get("thinking")
        requested = ("off" if thinking.get("enabled") is False else thinking.get("effort")) if isinstance(thinking, dict) else None
        permission = defaults.get("default_permission_mode") or ("yolo" if defaults.get("yolo") is True else "manual")
        values = config_patch(dict(model=model["id"], thinking=requested if requested in model["efforts"] else model["default"],
                                   permission_mode=permission))
    return dict(models=models, values=values)


class SessionOptions:
    def __init__(self, data):
        self.models = {m["id"]: dict(m, efforts=list(m["efforts"])) for m in data["models"]}
        self.original = config_patch(data["values"])
        self.values = dict(self.original)

    def choices(self, field):
        return list(self.models) if field == "model" else list(PERMISSIONS) if field == "permission_mode" else list(self.models[self.values["model"]]["efforts"])

    def select(self, field, value):
        if field not in FIELDS or value not in self.choices(field):
            raise ProtocolError(t("此配置选项不适用于当前模型"))
        self.values[field] = value
        if field == "model" and self.values["thinking"] not in self.choices("thinking"):
            self.values["thinking"] = self.models[value]["default"]

    def apply_last(self, values):
        """Apply a previously saved local default where this remote catalog allows it."""
        if not isinstance(values, dict):
            return
        model = values.get("model")
        if model in self.models:
            self.select("model", model)
        thinking = values.get("thinking")
        if thinking in self.choices("thinking"):
            self.select("thinking", thinking)
        permission = values.get("permission_mode")
        if permission in self.choices("permission_mode"):
            self.select("permission_mode", permission)

    def validate(self, values):
        values = config_patch(values)
        if set(values) != set(FIELDS) or values["model"] not in self.models:
            raise ProtocolError(t("会话配置不完整，请重新选择"))
        if values["thinking"] not in self.models[values["model"]]["efforts"]:
            raise ProtocolError(t("此配置选项不适用于当前模型"))
        return values

    def patch(self, values=None):
        values = self.validate(self.values if values is None else values)
        result = {k: v for k, v in values.items() if self.original[k] != v}
        if "model" in result:
            result["thinking"] = values["thinking"]
        return result

    def label(self, field, value=None):
        value = self.values[field] if value is None else value
        if field == "model":
            return self.models[value]["label"]
        if field == "permission_mode":
            return {"manual": t("总是询问"), "yolo": t("必要时询问"), "auto": t("从不询问")}[value] + " (" + value + ")"
        return {"off": t("关闭"), "on": t("开启"), "minimal": t("最低"), "low": t("低"),
                "medium": t("中"), "high": t("高"), "xhigh": t("极高"), "max": t("最高")}.get(value, value)


def field_label(field):
    return {"model": t("模型"), "thinking": t("思考强度"), "permission_mode": t("权限"),
            "display_mode": t("显示模式")}[field]


def permission_description(mode):
    return {"manual": t("自动读取；其他操作先询问。"),
            "yolo": t("常规编辑和命令自动执行；风险操作仍询问。"),
            "auto": t("操作和问题自动决策；计划模式仍需确认。")}[mode]
