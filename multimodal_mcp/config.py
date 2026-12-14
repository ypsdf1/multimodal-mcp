"""配置解析模块。

读取 models.json 的「配置部分→1→模型配置」板块下的：
  - 自定义供应商（含 baseurl）
  - 内置供应商（含 供应商名字，URL 从 供应商.json 按路径查找）
并注册每个供应商「可用模型」列表中的模型 → 端点。

逻辑对齐 AIChatManager.java：
  - 内置供应商名字为空 → 跳过（模板占位）
  - baseUrl/apiKey 缺失 → 跳过
  - 供应商.json 路径查找：支持分组/嵌套，键名大小写不敏感 + token 级模糊匹配
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_FILE = BASE_DIR / "models.json"
PROVIDERS_FILE = BASE_DIR / "供应商.json"

DEFAULT_CONTEXT = "200000"


@dataclass
class Endpoint:
    model: str
    base_url: str
    api_key: str
    max_token: str
    provider_name: str  # 内置=供应商路径，自定义="自定义"
    is_custom: bool


class ModelResolver:
    """模型名 → 端点 的解析器，每次使用前 reload() 读最新配置。"""

    def __init__(self):
        self.endpoints: dict[str, Endpoint] = {}
        self.default_models: list[str] = []  # 各供应商「默认使用」
        self.providers_cache: dict | None = None

    # ---------- 配置加载 ----------

    def _load_providers(self) -> dict:
        if self.providers_cache is None:
            if not PROVIDERS_FILE.exists():
                self.providers_cache = {}
            else:
                self.providers_cache = json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
        return self.providers_cache

    def reload(self) -> None:
        self.endpoints.clear()
        self.default_models.clear()
        self.providers_cache = None

        if not MODELS_FILE.exists():
            return
        data = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        config = data.get("配置部分", {})
        section1 = config.get("1", {})
        model_config = section1.get("模型配置", {})

        for supplier, scfg in model_config.items():
            if not isinstance(scfg, dict):
                continue

            is_custom = "baseurl" in scfg
            is_builtin = "供应商名字" in scfg
            if not is_custom and not is_builtin:
                continue

            api_key = str(scfg.get("apikey", "")).strip()
            max_token = str(scfg.get("max_token", "")).strip() or DEFAULT_CONTEXT

            if is_custom:
                base_url = str(scfg.get("baseurl", "")).strip()
                provider_name = "自定义"
            else:
                provider_name = str(scfg.get("供应商名字", "")).strip()
                if not provider_name:
                    # 空模板（供应商名字=''）不是有效配置，直接跳过
                    continue
                base_url = self._find_provider_url(provider_name) or ""

            if not base_url or not api_key:
                continue

            models = scfg.get("可用模型", [])
            if isinstance(models, str):
                models = [models]
            for m in models:
                m = str(m).strip()
                if m:
                    self.endpoints[m] = Endpoint(
                        model=m,
                        base_url=base_url,
                        api_key=api_key,
                        max_token=max_token,
                        provider_name=provider_name,
                        is_custom=is_custom,
                    )

            # 默认使用 → 全局默认识别模型队列
            default_use = str(scfg.get("默认使用", "")).strip()
            if default_use:
                self.default_models.append(default_use)
            elif models:
                self.default_models.append(str(models[0]).strip())

    # ---------- 供应商.json 路径查找（对齐 Java findProviderUrl） ----------

    @staticmethod
    def _extract_tokens(s: str) -> list[str]:
        return re.findall(r"[\u4e00-\u9fa5]+|[a-zA-Z0-9]+", s.lower())

    @classmethod
    def _get_element_ignore_case(cls, obj: dict, key: str):
        # 1. 精确
        if key in obj:
            return obj[key]
        # 2. 大小写不敏感
        lower = key.lower()
        for k, v in obj.items():
            if k.lower() == lower:
                return v
        # 3. token 级匹配：key 的所有 token 都被某个 entry key 的 token 覆盖
        key_tokens = cls._extract_tokens(key)
        if key_tokens:
            for k, v in obj.items():
                entry_tokens = cls._extract_tokens(k)
                if not entry_tokens:
                    continue
                if all(any(kt in et for et in entry_tokens) for kt in key_tokens):
                    return v
        # 4. 兜底：去分隔符后双向包含
        key_clean = re.sub(r"[\s_\-]", "", lower)
        for k, v in obj.items():
            entry_clean = re.sub(r"[\s_\-]", "", k.lower())
            if key_clean in entry_clean or entry_clean in key_clean:
                return v
        return None

    @classmethod
    def _find_first_url(cls, obj) -> str | None:
        if isinstance(obj, str) and obj.startswith("http"):
            return obj
        if isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, (str, dict)):
                    url = cls._find_first_url(v)
                    if url:
                        return url
        return None

    @classmethod
    def _find_url_in_object(cls, obj: dict, parts: list[str]) -> str | None:
        el = cls._get_element_ignore_case(obj, parts[0])
        if el is None:
            return None
        if len(parts) == 1:
            if isinstance(el, str):
                return el
            if isinstance(el, dict):
                return cls._find_first_url(el)
            return None
        if isinstance(el, dict):
            return cls._find_url_in_object(el, parts[1:])
        return None

    def _find_provider_url(self, provider_path: str) -> str | None:
        providers = self._load_providers()
        if not providers:
            return None
        parts = [p for p in provider_path.split("/") if p.strip()]
        if not parts:
            return None

        first = parts[0].strip()
        # 第1段是顶层分组名（国产/非国产/芯片厂商...）→ 在该分组里找
        if first in providers and isinstance(providers[first], dict):
            rest = parts[1:]
            return self._find_url_in_object(providers[first], rest) if rest else None
        # 第1段不是分组名 → 在所有顶层分组里尝试匹配
        for v in providers.values():
            if isinstance(v, dict):
                url = self._find_url_in_object(v, parts)
                if url:
                    return url
        return None

    # ---------- URL 拼接（对齐 Java buildRequestUrl） ----------

    @staticmethod
    def build_request_url(ep: Endpoint, auto_append: bool = True) -> str:
        url = ep.base_url.rstrip("/")
        need_append = (not ep.is_custom) or auto_append
        # 防御：已含 chat/completions 不再补
        if need_append and "chat/completions" not in url:
            url += "/chat/completions"
        return url

    # ---------- 模型解析 ----------

    def resolve(self, model: str | None) -> Endpoint | None:
        self.reload()
        if not model:
            for d in self.default_models:
                if d in self.endpoints:
                    return self.endpoints[d]
            return next(iter(self.endpoints.values()), None)
        return self.endpoints.get(model)

    def list_models(self) -> list[dict]:
        self.reload()
        out = []
        for ep in self.endpoints.values():
            out.append({
                "model": ep.model,
                "provider": ep.provider_name,
                "is_custom": ep.is_custom,
                "base_url": ep.base_url,
            })
        return out

    def default_model_names(self) -> list[str]:
        self.reload()
        return self.default_models


def disable_provider_kind(kind: str) -> dict:
    """按类型停用供应商（写 models.json），返回 {ok, disabled:[供应商名], error?}。

    kind='builtin' → 停用所有内置供应商（保留自定义）
    kind='custom'  → 停用所有自定义供应商（保留内置）

    实现：models.json 的「模型配置」是 dict，python json.loads 保序。
    只保留在用那类的供应商键，被停用那类的整段数据由调用方先存进 DB snapshot
    （见 auth.save_models_snapshot），这里只负责改盘。
    """
    import json as _json
    if not MODELS_FILE.exists():
        return {"ok": False, "error": "models.json 不存在"}
    try:
        data = _json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        return {"ok": False, "error": f"models.json 解析失败: {e}"}

    config = data.get("配置部分", {})
    section1 = config.get("1", {})
    model_config = section1.get("模型配置", {})
    if not isinstance(model_config, dict):
        return {"ok": False, "error": "模型配置 不是对象"}

    disabled_names = []
    new_config: dict = {}
    for supplier, scfg in model_config.items():
        if not isinstance(scfg, dict):
            new_config[supplier] = scfg
            continue
        is_custom = "baseurl" in scfg
        is_builtin = "供应商名字" in scfg
        # 判断该供应商属于哪类
        if kind == "builtin" and is_builtin:
            disabled_names.append(supplier)
            continue  # 停用：不写回
        if kind == "custom" and is_custom:
            disabled_names.append(supplier)
            continue  # 停用：不写回
        new_config[supplier] = scfg

    section1["模型配置"] = new_config
    config["1"] = section1
    data["配置部分"] = config
    MODELS_FILE.write_text(_json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "disabled": disabled_names}


def _load_models_json() -> dict | None:
    """读 models.json 全量数据，失败返回 None。"""
    import json as _json
    if not MODELS_FILE.exists():
        return None
    try:
        return _json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_models_json(data: dict) -> dict:
    """写回 models.json，返回 {ok, error?}。"""
    import json as _json
    try:
        MODELS_FILE.write_text(_json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": f"写 models.json 失败: {e}"}


def get_current_models() -> dict:
    """读当前模型配置详情：每个供应商的 baseurl/供应商名字/可用模型/默认使用/是否在用。
    供面板展示「当前用什么模型」。"""
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    model_config = (data.get("配置部分", {}).get("1", {}).get("模型配置", {})) or {}
    providers = []
    for supplier, scfg in model_config.items():
        if not isinstance(scfg, dict):
            continue
        is_custom = "baseurl" in scfg
        is_builtin = "供应商名字" in scfg
        if not is_custom and not is_builtin:
            continue
        models = scfg.get("可用模型", [])
        if isinstance(models, str):
            models = [models]
        providers.append({
            "supplier": supplier,
            "is_custom": is_custom,
            "baseurl": str(scfg.get("baseurl", "")).strip(),
            "provider_name": str(scfg.get("供应商名字", "")).strip(),
            "models": [str(m).strip() for m in models if str(m).strip()],
            "default_model": str(scfg.get("默认使用", "")).strip(),
            "max_token": str(scfg.get("max_token", "")).strip(),
        })
    # 当前实际生效的默认识别模型（RESOLVER 的默认队列）
    RESOLVER.reload()
    active_default = RESOLVER.default_model_names()
    return {"ok": True, "providers": providers, "active_default": active_default}


def verify_provider_connection(baseurl: str, apikey: str, model: str, timeout: int = 20) -> dict:
    """保存前连通性验证：按填写的信息给厂家打一发"你好"。

    baseurl 补全规则与识别请求一致：已含 chat/completions 不再补，否则在 url 后补。
    流式（stream=true）和非流式都算成功，只要模型在预定时间内有回复。
    返回 {ok, error?, reply?}：
      ok=True   模型有回复（流式/非流式均可），可正常保存
      ok=False  超时/报错，前端应弹窗提示用户"可能信息错了"
    """
    import requests as _requests
    baseurl = (baseurl or "").strip().rstrip("/")
    apikey = (apikey or "").strip()
    model = (model or "").strip()
    if not baseurl or not apikey or not model:
        return {"ok": False, "error": "baseurl / apikey / 模型 都不能为空"}

    # URL 补全（对齐 build_request_url：已含 chat/completions 不再补）
    url = baseurl
    if "chat/completions" not in url:
        url += "/chat/completions"

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Authorization": f"Bearer {apikey}",
    }
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "你好"}],
        "stream": True,
        "max_tokens": 64,
    }

    # 1) 先尝试流式：只要收到任何一个有效内容块就算通
    try:
        with _requests.post(url, json=body, headers=headers, timeout=(10, timeout), stream=True) as resp:
            if resp.status_code == 200:
                got_content = False
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = __import__("json").loads(payload)
                    except Exception:
                        continue
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        piece = delta.get("content")
                        if piece and str(piece).strip():
                            got_content = True
                            break
                    if got_content:
                        break
                if got_content:
                    return {"ok": True, "reply": "(流式回复已收到)"}
                # 200 但一个内容块都没收到 → 再试非流式兜底
            else:
                err_text = resp.text[:300]
    except _requests.exceptions.Timeout:
        return {"ok": False, "error": f"等待模型回复超时（{timeout}s），可能 baseurl/apikey/模型名 填错了"}
    except _requests.exceptions.RequestException as e:
        return {"ok": False, "error": f"请求失败: {e}"}
    else:
        err_text = ""

    # 2) 非流式兜底（部分厂家不支持 stream 参数）
    body["stream"] = False
    try:
        resp = _requests.post(url, json=body, headers=headers, timeout=(10, timeout))
    except _requests.exceptions.Timeout:
        return {"ok": False, "error": f"等待模型回复超时（{timeout}s），可能 baseurl/apikey/模型名 填错了"}
    except _requests.exceptions.RequestException as e:
        return {"ok": False, "error": f"请求失败: {e}"}

    if resp.status_code == 200:
        try:
            data = resp.json()
        except Exception:
            return {"ok": False, "error": f"响应不是 JSON: {resp.text[:200]}"}
        # HTTP 200 + 合法响应结构 = 连接成功（key/baseurl/模型名都是对的）。
        # content 为空也算通：部分网关/模型对"你好"这种问候不回内容（如 amd），
        # 但能正常返回 choices 结构就说明端点可用。
        if isinstance(data, dict) and ("choices" in data or "id" in data or "model" in data):
            choices = data.get("choices") or []
            content = ""
            if choices:
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or "")
            if content.strip():
                return {"ok": True, "reply": content[:100]}
            return {"ok": True, "reply": "(接口连通，模型未返回文字内容)"}
        return {"ok": False, "error": f"响应结构异常: {str(data)[:200]}"}
    return {"ok": False, "error": f"HTTP {resp.status_code}: {err_text or resp.text[:300]}"}


def add_custom_provider(cfg: dict, force: bool = False) -> dict:
    """添加/更新「自定义供应商」（写 models.json）。
    cfg: {baseurl, apikey, max_token, models:[...], default_model}
    force=False 时先做连通性验证（打一发"你好"），验证失败返回 need_confirm=True，
    由前端弹窗让用户选择"强制保存"还是"重新填写"；force=True 跳过验证直接保存。
    返回 {ok, error?, need_confirm?}"""
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    section1 = data.get("配置部分", {}).get("1", {})
    model_config = section1.setdefault("模型配置", {})

    baseurl = str(cfg.get("baseurl", "")).strip()
    apikey = str(cfg.get("apikey", "")).strip()
    models = cfg.get("models", [])
    if isinstance(models, str):
        models = [m.strip() for m in models.splitlines() if m.strip()]
    models = [str(m).strip() for m in models if str(m).strip()]
    default_model = str(cfg.get("default_model", "")).strip()
    max_token = str(cfg.get("max_token", "")).strip()

    if not baseurl:
        return {"ok": False, "error": "baseurl 不能为空"}
    if not apikey:
        return {"ok": False, "error": "apikey 不能为空"}
    if not models:
        return {"ok": False, "error": "可用模型不能为空"}
    if default_model and default_model not in models:
        default_model = models[0]  # 默认模型必须在可用模型里

    # 保存前连通性验证：给厂家打一发"你好"，模型有回复（流式/非流式）才算通过。
    # force=True（前端弹窗里用户选"强制保存"）时跳过验证直接保存。
    if not force:
        test_model = default_model or models[0]
        verify = verify_provider_connection(baseurl, apikey, test_model)
        if not verify["ok"]:
            return {"ok": False, "need_confirm": True, "error": verify["error"]}

    # 写入「自定义供应商」键（已存在则覆盖更新）
    model_config["自定义供应商"] = {
        "baseurl": baseurl,
        "apikey": apikey,
        "max_token": max_token or "",
        "可用模型": models,
        "默认使用": default_model or models[0],
    }
    section1["模型配置"] = model_config
    data["配置部分"]["1"] = section1
    result = _save_models_json(data)
    if not result["ok"]:
        return result
    RESOLVER.reload()
    return {"ok": True}


def set_builtin_default(supplier: str, model: str, apikey: str | None = None) -> dict:
    """改指定供应商的「默认使用」模型（必须在它的可用模型里）。
    支持内置供应商和自定义供应商；apikey 传入时覆盖该供应商已配置的 key。
    supplier: 供应商键名（如「内置供应商」「自定义供应商」）；model: 要设的模型名。
    返回 {ok, error?}"""
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    model_config = data.get("配置部分", {}).get("1", {}).get("模型配置", {})
    scfg = model_config.get(supplier)
    if not isinstance(scfg, dict):
        return {"ok": False, "error": f"供应商「{supplier}」不存在"}
    is_custom = "baseurl" in scfg
    is_builtin = "供应商名字" in scfg
    if not is_custom and not is_builtin:
        return {"ok": False, "error": f"供应商「{supplier}」不是有效配置"}
    # 自定义供应商必须有 baseurl 才能用
    if is_custom and not str(scfg.get("baseurl", "")).strip():
        return {"ok": False, "error": f"自定义供应商「{supplier}」还没填 baseurl，请先在「添加自定义模型」里配置"}
    models = scfg.get("可用模型", [])
    if isinstance(models, str):
        models = [models]
    models = [str(m).strip() for m in models if str(m).strip()]
    if not models:
        return {"ok": False, "error": f"供应商「{supplier}」的可用模型为空"}
    if model not in models:
        return {"ok": False, "error": f"模型「{model}」不在「{supplier}」的可用模型里"}
    scfg["默认使用"] = model
    # 传入 apikey 时覆盖（切换供应商验证通过后用新 key）
    if apikey is not None and str(apikey).strip():
        scfg["apikey"] = str(apikey).strip()
    result = _save_models_json(data)
    if not result["ok"]:
        return result
    RESOLVER.reload()
    return {"ok": True}


def _clean_url(u: str) -> str:
    """清洗供应商.json 里的 URL（部分条目带前导空格/尾随空格）。"""
    return str(u).strip()


def refresh_supplier_models(supplier: str, apikey: str | None = None) -> dict:
    """拉取指定供应商的模型列表（面板「拉取模型」按钮用）。
    apikey 不传 → 用 models.json 里该供应商已配置的 key（当前供应商拉模型不用重新填 key）。
    返回 {ok, models:[...], error?}"""
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    model_config = data.get("配置部分", {}).get("1", {}).get("模型配置", {})
    scfg = model_config.get(supplier)
    if not isinstance(scfg, dict):
        return {"ok": False, "error": f"供应商「{supplier}」不存在"}
    is_custom = "baseurl" in scfg
    is_builtin = "供应商名字" in scfg
    if not is_custom and not is_builtin:
        return {"ok": False, "error": f"供应商「{supplier}」不是有效配置"}
    # baseurl：自定义直接取；内置从供应商.json 按路径查
    if is_custom:
        base_url = str(scfg.get("baseurl", "")).strip()
        if not base_url:
            return {"ok": False, "error": f"自定义供应商「{supplier}」还没填 baseurl，请先在「添加自定义模型」里配置"}
    else:
        provider_name = str(scfg.get("供应商名字", "")).strip()
        if not provider_name:
            return {"ok": False, "error": f"内置供应商「{supplier}」的供应商名字为空"}
        RESOLVER.reload()
        base_url = RESOLVER._find_provider_url(provider_name) or ""
        if not base_url:
            return {"ok": False, "error": f"在 供应商.json 里找不到「{provider_name}」的 URL"}
    # apikey：传入的优先，否则用 models.json 里已配置的（当前供应商不用再填）
    use_key = str(apikey).strip() if apikey and str(apikey).strip() else str(scfg.get("apikey", "")).strip()
    if not use_key:
        return {"ok": False, "error": f"供应商「{supplier}」没有配置 apikey，请先填写"}
    return fetch_remote_models(base_url, use_key)


def list_all_providers() -> dict:
    """列出 供应商.json 里的全部供应商（含嵌套结构），供面板「切换供应商」下拉用。

    遍历「国产」「非国产」「芯片厂商」等分组 → 供应商 → 计费方式/嵌套 → URL。
    返回 {ok, providers:[{path, name, url}], error?}：
      path: 完整路径（如「芯片厂商/amd」「国产/阿里系/千问AI平台/按量计费」），
            与 models.json「供应商名字」字段的格式一致（RESOLVER 按路径查 URL）
      name: 最后一段名字（下拉显示用）
    """
    providers = RESOLVER._load_providers()
    if not providers:
        return {"ok": False, "error": "供应商.json 不存在或为空"}

    SKIP_KEYS = {"说明", "备注", "特别说明", "添加方法", "openai协议"}
    out = []

    def _walk(node, path: list):
        if isinstance(node, str):
            # 直接是 URL
            if node.strip().startswith("http") and path:
                out.append({
                    "path": "/".join(path),
                    "name": path[-1],
                    "url": _clean_url(node),
                })
            return
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            ks = str(k).strip()
            if ks in SKIP_KEYS:
                continue
            if isinstance(v, str) and v.strip().startswith("http"):
                # 键直接映射 URL（如 "deepseek": "https://..."）
                out.append({
                    "path": "/".join(path + [ks]),
                    "name": ks,
                    "url": _clean_url(v),
                })
            elif isinstance(v, dict):
                _walk(v, path + [ks])

    for group, gval in providers.items():
        gs = str(group).strip()
        if gs in SKIP_KEYS:
            continue
        _walk(gval, [gs])

    return {"ok": True, "providers": out}


# 拼音排序：把中文名转成拼音，再和英文名放进同一条 A-Z 序列。
# pypinyin 是可选依赖（两个启动脚本都会自动安装）；万一没装也不抛异常，
# 退回到按原字符串 casefold 排序，服务照常启动。
try:
    from pypinyin import lazy_pinyin as _lazy_pinyin

    from functools import lru_cache

    @lru_cache(maxsize=8192)
    def _pinyin(name: str) -> str:
        """中文转拼音并转小写，用于字母序比较。

        errors="default" 让非中文部分（英文字母、数字、括号、斜杠）原样保留：
          「七牛云」→「qiniuyun」
          「Claude(Anthropic)」→「claude(anthropic)」
          「上海人工智能实验室/Atria」→「shanghairengongzhinengshiyanshi/atria」
        """
        return "".join(_lazy_pinyin(name, errors="default")).casefold()
except Exception:  # 依赖缺失时的兜底：不转拼音，至少不崩
    def _pinyin(name: str) -> str:
        return str(name or "").casefold()


def _sort_key(path: str):
    """排序键：按「供应商名字」的拼音字母序排，忽略顶层分组前缀。

    path 形如「国产/deepseek」「国产/七牛云」「国产/mimo/按量计费」
    「中国台湾/BazaarLink」「芯片厂商/amd」，第一段只是分类
    （国产/非国产/芯片厂商/中国台湾），不参与主排序，否则同名供应商会被拆散。

    规则：
      1) 去掉第一段分组，只拿供应商名字排序；
      2) 名字统一转成拼音 + 小写后比较，中文和英文并入同一条 A-Z 序列：
         deepseek < kimi < MiniMax < mimo，七牛云(qiniuyun) 落在 Q 段，
         不会再出现「英文 Z 排完，中文 Q、S 又跟在后面」的乱序；
      3) 名字拼音完全相同时，用完整路径兜底，保证顺序稳定不抖动。
    """
    p = str(path or "").strip()
    segs = [s for s in p.split("/") if s.strip()]
    # 有分组前缀就去掉（只去掉第一段），单段路径原样使用
    name = "/".join(segs[1:]) if len(segs) > 1 else p
    return (_pinyin(name), _pinyin(p))


def switch_provider(provider_path: str, apikey: str, models: list | None = None) -> dict:
    """从「切换供应商」下拉切换到 供应商.json 里的任意供应商（写 models.json）。

    provider_path: 供应商.json 里的完整路径（如「芯片厂商/amd」）
    apikey: 厂家 key（切换前已在前端验证过连通性）
    models: 可选模型列表；不传则自动打该供应商 /models 接口拉取。
            拉不到也不阻断切换（写空模型列表，用户可后续在「添加自定义模型」补充）。

    行为：
      - models.json「模型配置」里已有同名条目 → 更新 apikey（和模型列表）
      - 没有 → 新建内置供应商条目（供应商名字=路径，URL 由 RESOLVER 从 供应商.json 查）
    返回 {ok, supplier_key, models, error?}
    """
    provider_path = (provider_path or "").strip()
    apikey = (apikey or "").strip()
    if not provider_path:
        return {"ok": False, "error": "provider_path 不能为空"}
    if not apikey:
        return {"ok": False, "error": "apikey 不能为空"}

    # 1) 校验供应商在 供应商.json 里存在且能查到 URL
    RESOLVER.reload()
    base_url = RESOLVER._find_provider_url(provider_path)
    if not base_url:
        return {"ok": False, "error": f"供应商.json 里找不到「{provider_path}」的 URL"}

    # 2) 模型列表：传入的优先，否则自动拉 /models
    use_models = [str(m).strip() for m in (models or []) if str(m).strip()]
    auto_note = ""
    if not use_models:
        fetched = fetch_remote_models(base_url, apikey)
        if fetched.get("ok"):
            use_models = fetched["models"]
            auto_note = f"已自动拉取 {len(use_models)} 个模型"
        else:
            auto_note = f"自动拉取模型失败（{fetched.get('error', '')[:80]}），可稍后在「添加自定义模型」里补充"

    # 3) 写 models.json：同路径条目更新，否则新建
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    section1 = data.get("配置部分", {}).get("1", {})
    model_config = section1.setdefault("模型配置", {})

    existing_key = None
    for k, v in model_config.items():
        if isinstance(v, dict) and str(v.get("供应商名字", "")).strip() == provider_path:
            existing_key = k
            break

    if existing_key:
        # 已有条目：更新 apikey + 模型（模型列表为空时保留原有）
        scfg = model_config[existing_key]
        scfg["apikey"] = apikey
        if use_models:
            scfg["可用模型"] = use_models
            if str(scfg.get("默认使用", "")).strip() not in use_models:
                scfg["默认使用"] = use_models[0]
        supplier_key = existing_key
    else:
        # 新建条目：键名用「供应商名字-序号」避免和现有键冲突
        supplier_key = provider_path
        idx = 2
        while supplier_key in model_config:
            supplier_key = f"{provider_path}-{idx}"
            idx += 1
        model_config[supplier_key] = {
            "供应商名字": provider_path,
            "apikey": apikey,
            "max_token": "",
            "可用模型": use_models,
            "默认使用": use_models[0] if use_models else "",
        }

    section1["模型配置"] = model_config
    data["配置部分"]["1"] = section1
    result = _save_models_json(data)
    if not result["ok"]:
        return result
    RESOLVER.reload()
    return {"ok": True, "supplier_key": supplier_key, "models": use_models, "note": auto_note}


def verify_supplier(supplier: str, model: str | None = None, apikey: str | None = None) -> dict:
    """验证指定供应商的连通性（面板「切换供应商」用）。
    从 models.json 读该供应商的 baseurl / apikey / 可用模型，
    用传入的 apikey（若有）覆盖，给厂家打一发"你好"验证。
    返回 {ok, error?, reply?}"""
    data = _load_models_json()
    if data is None:
        return {"ok": False, "error": "models.json 不存在或解析失败"}
    model_config = data.get("配置部分", {}).get("1", {}).get("模型配置", {})
    scfg = model_config.get(supplier)
    if not isinstance(scfg, dict):
        return {"ok": False, "error": f"供应商「{supplier}」不存在"}
    is_custom = "baseurl" in scfg
    is_builtin = "供应商名字" in scfg
    if not is_custom and not is_builtin:
        return {"ok": False, "error": f"供应商「{supplier}」不是有效配置"}
    # baseurl：自定义直接取；内置从供应商.json 按路径查
    if is_custom:
        base_url = str(scfg.get("baseurl", "")).strip()
        if not base_url:
            return {"ok": False, "error": f"自定义供应商「{supplier}」还没填 baseurl，请先在「添加自定义模型」里配置"}
    else:
        provider_name = str(scfg.get("供应商名字", "")).strip()
        if not provider_name:
            return {"ok": False, "error": f"内置供应商「{supplier}」的供应商名字为空"}
        RESOLVER.reload()
        base_url = RESOLVER._find_provider_url(provider_name) or ""
        if not base_url:
            return {"ok": False, "error": f"在 供应商.json 里找不到「{provider_name}」的 URL"}
    # apikey：传入的优先，否则用 models.json 里已配置的
    use_key = str(apikey).strip() if apikey and str(apikey).strip() else str(scfg.get("apikey", "")).strip()
    if not use_key:
        return {"ok": False, "error": f"供应商「{supplier}」没有配置 apikey，请输入"}
    # 模型：传入的优先，否则用可用模型第一个
    models = scfg.get("可用模型", [])
    if isinstance(models, str):
        models = [models]
    models = [str(m).strip() for m in models if str(m).strip()]
    if not models:
        return {"ok": False, "error": f"供应商「{supplier}」的可用模型为空"}
    use_model = model.strip() if model and model.strip() else models[0]
    if use_model not in models:
        return {"ok": False, "error": f"模型「{use_model}」不在「{supplier}」的可用模型里"}
    return verify_provider_connection(base_url, use_key, use_model)


def fetch_remote_models(baseurl: str, apikey: str, timeout: int = 30) -> dict:
    """用填写的 baseurl + apikey 拉取模型列表（打 OpenAI 标准 GET {base}/models 接口）。

    baseurl 拼接规则（对齐 build_request_url 的补全逻辑，但目标是 /models 不是 /chat/completions）：
      - 用户填的 baseurl 若已含 "chat/completions" → 去掉它，得到根路径，再加 /models
      - 否则 → 直接 baseurl + /models
    即用户只需填到 /v1 或 /v1/chat/completions，拉模型统一打 {根路径}/models，
    不需要用户自己填 /v1/models。
    返回 {ok, models:[...], error?}。
    """
    import requests as _requests
    baseurl = (baseurl or "").strip().rstrip("/")
    apikey = (apikey or "").strip()
    if not baseurl:
        return {"ok": False, "error": "baseurl 不能为空"}
    if not apikey:
        return {"ok": False, "error": "apikey 不能为空"}
    # 去掉可能的 /chat/completions 后缀，得到根路径
    root = baseurl
    if "chat/completions" in root:
        root = root.split("chat/completions")[0].rstrip("/")
    # 已写完整 /models 地址就不再补
    url = root if root.endswith("/models") else root + "/models"
    headers = {"Authorization": f"Bearer {apikey}"}
    try:
        resp = _requests.get(url, headers=headers, timeout=timeout)
    except _requests.exceptions.RequestException as e:
        return {"ok": False, "error": f"请求失败: {e}"}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    try:
        data = resp.json()
    except Exception:
        return {"ok": False, "error": f"响应不是 JSON: {resp.text[:300]}"}
    # OpenAI 标准返回 {"data":[{"id":"model-name",...},...]}；兼容纯字符串数组
    items = data.get("data") if isinstance(data, dict) else data
    models = []
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                mid = str(it.get("id") or it.get("name") or "").strip()
            else:
                mid = str(it).strip()
            if mid and mid not in models:
                models.append(mid)
    if not models:
        return {"ok": False, "error": f"接口返回里没解析到模型: {str(data)[:300]}"}
    return {"ok": True, "models": models}


RESOLVER = ModelResolver()
