"""Visual Studio / Windows SDK 清单解析。

通过 aka.ms 下载 VS 通道清单（channel manifest），再定位 VS 功能清单
（Visual Studio manifest），从中收集可用的 MSVC 与 Windows SDK 版本，
并解析出具体包（package）的下载地址。
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.request

from .common import (
    USER_AGENT,
    normalize_sdk_version,
    parse_sdk_version,
    sanitize_url,
    sdk_version_matches,
    version_key,
)

# SDK 组件包 id 形如 microsoft.visualstudio.component.windows11sdk.28000
# 兼容未来主版本（windows12sdk / windows13sdk 等），不再写死 10 / 11 前缀
_SDK_COMPONENT_RE = re.compile(r"^microsoft\.visualstudio\.component\.windows\d+sdk\.(\d+)$")

MANIFEST_URLS = {
    "latest": "https://aka.ms/vs/stable/channel",
    "2026": "https://aka.ms/vs/18/stable/channel",
    "2022": "https://aka.ms/vs/17/release/channel",
}

# 清单拉取的重试策略：网络抖动时指数退避重试（最多尝试 MAX_RETRIES 次）
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0


class ManifestError(Exception):
    """清单获取或解析失败。"""


def _first(items, cond=lambda x: True, default=None):
    return next((item for item in items if cond(item)), default)


def _latest_version(versions) -> str:
    """从版本集合中取数值意义上的最新版本。"""
    return max(versions, key=version_key)


def _fetch_json(url: str, ssl_context=None, timeout: float = 60.0):
    """下载并解析 JSON；网络抖动时指数退避重试。

    证书校验失败与非法 URL 不重试（重试无意义，前者交给 certifi 回退逻辑）。
    """
    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            # 清单 URL 来自上游字符串，可能含未编码非法字符，统一转义后再请求
            req = urllib.request.Request(sanitize_url(url), headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, context=ssl_context, timeout=timeout) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.URLError as err:
            cause = err.args[0] if err.args else None
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise
            last_error = err
        except http.client.InvalidURL:
            raise
        except (http.client.HTTPException, ConnectionError) as err:
            last_error = err
        if attempt < MAX_RETRIES - 1:
            time.sleep(RETRY_BASE_DELAY * (2**attempt))
    assert last_error is not None
    raise last_error


def _load_with_cert_fallback(url: str):
    """下载 JSON；若遇证书校验失败则尝试用 certifi 的 Mozilla 根证书重试。"""
    try:
        return _fetch_json(url)
    except urllib.error.URLError as err:
        cause = err.args[0] if err.args else None
        if not isinstance(cause, ssl.SSLCertVerificationError):
            raise
        try:
            import certifi
        except ModuleNotFoundError:
            raise ManifestError(
                "SSL 证书校验失败，且未安装 certifi 包。请先 `pip install certifi`，"
                "或更新 Windows 受信任根证书。"
            ) from err
        ctx = ssl.create_default_context(cafile=certifi.where())
        return _fetch_json(url, ssl_context=ctx)


class VSCatalog:
    """封装 VS 通道清单与功能清单，提供版本枚举与包解析能力。"""

    def __init__(self, vs: str = "latest", preview: bool = False):
        self.vs = vs
        self.preview = preview
        channel_url = MANIFEST_URLS[vs]
        self.channel = _load_with_cert_fallback(channel_url)

        channel_items = self.channel.get("channelItems") if isinstance(self.channel, dict) else None
        if not isinstance(channel_items, list):
            raise ManifestError("通道清单结构异常：缺少 channelItems 列表")
        item_name = "Microsoft.VisualStudio.Manifests.VisualStudio"
        item = _first(channel_items, lambda x: isinstance(x, dict) and x.get("id") == item_name)
        if item is None:
            raise ManifestError(f"通道清单中找不到 {item_name}")
        item_payloads = item.get("payloads")
        vs_url = None
        if isinstance(item_payloads, list) and item_payloads and isinstance(item_payloads[0], dict):
            vs_url = item_payloads[0].get("url")
        if not isinstance(vs_url, str) or not vs_url:
            raise ManifestError(f"通道清单项 {item_name} 缺少 payloads[0].url")
        self.vsmanifest = _load_with_cert_fallback(vs_url)
        packages = self.vsmanifest.get("packages") if isinstance(self.vsmanifest, dict) else None
        if not isinstance(packages, list):
            raise ManifestError("VS 清单结构异常：缺少 packages 列表")

        # 按小写 id 建立包索引（一个 id 可能对应多个包，取第一个匹配语言者）
        self.packages: dict[str, list[dict]] = {}
        for p in packages:
            if not isinstance(p, dict):
                continue
            pid = p.get("id")
            if not isinstance(pid, str) or not pid:
                continue
            self.packages.setdefault(pid.lower(), []).append(p)

        self.msvc_versions: dict[str, str] = {}  # 显示版本 -> 包 id
        self.sdk_versions: dict[str, str] = {}  # SDK 完整版本号（如 10.0.28000.0）-> 包 id
        self._collect_versions()

    # ------------------------------------------------------------------ 版本收集
    def _collect_versions(self):
        for pid in self.packages:
            if (
                pid.startswith("microsoft.vc.")
                and pid.endswith(".tools.hostx64.targetx64.base")
                and "premium" not in pid
            ):
                parts = pid.split(".")
                # 提取 "14.42"（段 2-3）；段数不足或版本段非纯数字时跳过（防畸形 id）
                if len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
                    self.msvc_versions[f"{parts[2]}.{parts[3]}"] = pid
            else:
                sdk_match = _SDK_COMPONENT_RE.match(pid)
                if sdk_match:
                    full = self._sdk_full_version(pid, sdk_match.group(1))
                    if full:
                        self.sdk_versions[full] = pid

        if not self.preview:
            # 非预览模式下，剔除预览版工具链对应的版本号
            preview_pkgs = self.packages.get("microsoft.vc.preview.tools.hostx64.targetx64", [])
            if preview_pkgs:
                # .get 防御：清单结构变化导致 preview 包缺 version 字段时不崩溃
                pver = ".".join((preview_pkgs[0].get("version") or "").split(".")[:2])
                if pver and pver[0].isnumeric():
                    self.msvc_versions.pop(pver, None)

    def _sdk_full_version(self, pid: str, build: str) -> str:
        """从 SDK 组件包及其依赖推导完整 SDK 版本（major.minor.build.0）。

        新版清单里组件 id 只带 build 号（如 windows11sdk.28000），依赖包
        （如 Win11SDK_10.0.28000）的 version 字段（10.0.28000.6）或 id 才带
        major/minor；依赖包 version 末段是包维护修订号，不是 SDK 目录版本，
        因此统一归一化为 major.minor.build.0（未来 11/12 主版本同样适用）。
        """
        pkg = self.packages[pid][0] if self.packages.get(pid) else {}
        deps = pkg.get("dependencies") or {}
        dep_ids = list(deps) if isinstance(deps, dict) else list(deps)

        def _is_sdk_dep(dep_id) -> bool:
            key = str(dep_id).lower()
            dep_pkgs = self.packages.get(key) or []
            dep_pkg = dep_pkgs[0] if dep_pkgs and isinstance(dep_pkgs[0], dict) else {}
            dep_pkg_id = str(dep_pkg.get("id") or "").lower()
            return "sdk" in key or "sdk" in dep_pkg_id

        # 优先 SDK 依赖，避免无关依赖（如工具包）排在前面时把其版本误当 SDK 版本
        ordered = [d for d in dep_ids if _is_sdk_dep(d)]
        ordered += [d for d in dep_ids if not _is_sdk_dep(d)]
        for dep_id in ordered:
            dep_pkgs = self.packages.get(str(dep_id).lower())
            dep_version = (dep_pkgs[0].get("version") or "") if dep_pkgs else ""
            parsed = parse_sdk_version(dep_version) if dep_version else None
            if parsed:
                return f"{parsed[0]}.{parsed[1]}.{parsed[2]}.0"
            # 依赖包缺 version 时，尝试从依赖 id 内嵌的版本号提取（如 Win11SDK_10.0.28000）
            embedded = re.search(r"(\d+\.\d+\.\d+)", str(dep_id))
            if embedded:
                return normalize_sdk_version(embedded.group(1))
        # 兼容旧清单/测试夹具：无依赖版本信息时，历史 windows10/11sdk 组件按 10.0.<build>.0 回退
        if pid.startswith(
            (
                "microsoft.visualstudio.component.windows10sdk.",
                "microsoft.visualstudio.component.windows11sdk.",
            )
        ):
            return normalize_sdk_version(f"10.0.{build}")
        return ""

    # ------------------------------------------------------------------ 版本解析
    def _resolve_version(self, versions: dict[str, str], version: str, label: str) -> str:
        """按精确 / 完整版本号 / 主版本前缀解析，返回包 id。

        - 空集合 → 抛 ManifestError（清单解析不到任何版本，避免 max() 裸 ValueError）；
        - 空串 → 数值最新版；
        - 精确命中（如 "14.42"）→ 直接返回；
        - 完整版本号（如 "14.42.34433"）→ 匹配其主版本前缀 "14.42"；
        - 主版本号前缀（如 "14.4"）→ 仅当候选唯一时返回，否则报错避免歧义。
        """
        if not versions:
            raise ManifestError(
                f"清单中未找到可用的 {label} 版本（可能是清单结构变化，或网络返回了异常数据）"
            )
        if not version:
            return versions[_latest_version(versions)]
        pid = versions.get(version)
        if pid is not None:
            return pid
        # 前缀匹配两条路径：
        #   v.startswith(version)      —— 输入为主版本前缀（"14.4" → "14.40"/"14.42"）
        #   version.startswith(v+".")  —— 输入为完整版本号（"14.42.34433" → "14.42"）
        cands = [v for v in versions if v.startswith(version) or version.startswith(v + ".")]
        if len(cands) == 1:
            return versions[cands[0]]
        if len(cands) > 1:
            raise ManifestError(
                f"{label} {version} 匹配到多个候选，请指定完整主版本号: " + ", ".join(sorted(cands))
            )
        raise ManifestError(f"未知的 {label} 版本: {version}")

    def resolve_msvc(self, version: str = "") -> tuple[str, str]:
        """根据（可能为空的）版本号解析出 (显示版本, 完整包 id)。"""
        pid = self._resolve_version(self.msvc_versions, version, "MSVC")
        display = pid.removeprefix("microsoft.vc.").removesuffix(".tools.hostx64.targetx64.base")
        return display, pid

    def resolve_sdk(self, version: str = "") -> tuple[str, str]:
        """根据（可能为空的）版本号解析出 (完整版本号, SDK 包 id)。

        支持完整版本号（"10.0.26100.0"）、三段版本（"10.0.26100"）、点分前缀
        （如 "10.0"，需唯一匹配）与 build 号（"26100"）；空串取数值最新版本。
        """
        if not self.sdk_versions:
            raise ManifestError(
                "清单中未找到可用的 Windows SDK 版本（可能是清单结构变化，或网络返回了异常数据）"
            )
        if not version.strip():
            latest = max(self.sdk_versions, key=version_key)
            return latest, self.sdk_versions[latest]
        cands = [v for v in self.sdk_versions if sdk_version_matches(version, v)]
        if len(cands) == 1:
            return cands[0], self.sdk_versions[cands[0]]
        if len(cands) > 1:
            raise ManifestError(
                f"Windows SDK {version} 匹配到多个候选，请指定完整版本号: "
                + ", ".join(sorted(cands))
            )
        raise ManifestError(f"未知的 Windows SDK 版本: {version}")

    # ------------------------------------------------------------------ 包查询
    def package(self, pid: str, lang: str | None = "en-US") -> dict | None:
        """按 id 取包；优先返回指定语言的变体（language 为 None 时返回第一个）。"""
        pkgs = self.packages.get(pid.lower())
        if not pkgs:
            return None
        return _first(pkgs, lambda p: p.get("language") in (None, lang), default=pkgs[0])

    def find_payload(self, pid: str, name_contains: str) -> dict | None:
        """在组件的全部变体中按 payload 文件名片段挑下载项。

        CMake / vcpkg 这类组件包按架构拆成多个 package（文件名带 x64 / x86 / arm64
        后缀），``package()`` 只取第一个匹配，会随机拿到别的架构，因此按文件名筛。
        """
        needle = name_contains.lower()
        for p in self.packages.get(pid.lower(), []):
            for payload in p.get("payloads") or []:
                if needle in (payload.get("fileName") or "").lower():
                    return payload
        return None
