"""core 层公共小工具，供各模块复用，避免重复定义。

- USER_AGENT    所有对外 HTTP 请求的统一 User-Agent；
- version_key   点分版本号 → 可比较 tuple（用于版本排序）；
- sanitize_url  URL 非法字符转义（percent-encoding），发请求前统一调用；
- SDK 版本工具  解析 / 规范化 / 匹配 Windows SDK 完整版本号（如 10.0.28000.0）。
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit, urlunsplit

USER_AGENT = "PortableMSVC/1.0"

# RFC 3986 中 path / query 允许保留的字符（unreserved 由 quote 自动保留）。
# 关键：把 "%" 纳入 safe，避免对已有的 %XX 二次编码（%20 → %2520）。
_PATH_SAFE = "/:@%!$&'()*+,;="
_QUERY_SAFE = "/?:@%!$&'()*+,;="


def sanitize_url(url: str) -> str:
    """把 URL 中的非法字符转义为 percent-encoding，保留已有 %XX 不二次编码。

    微软 VS 清单中部分下载链接的路径含未编码空格（如 "/w kits2/"），
    Python 的 http.client 会以 InvalidURL 直接拒绝。此函数按组件拆分后，
    仅对 path 与 query 做 RFC 3986 合规编码，覆盖空格、非 ASCII 及其它非法字符，
    结构（scheme / netloc / fragment）保持不变；合法 URL 输入时输出等于输入（幂等）。
    """
    parts = urlsplit(url)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            quote(parts.path, safe=_PATH_SAFE),
            quote(parts.query, safe=_QUERY_SAFE),
            parts.fragment,
        )
    )


def version_key(version: str) -> tuple:
    """把点分版本号转成可比较的 tuple，避免字符串排序错误（如 14.9 > 14.41）。

    非数字段按 0 处理以保证健壮性（如 "14.42.0-beta"）。
    """
    return tuple(int(seg) if seg.isdigit() else 0 for seg in version.split("."))


# Windows SDK 版本：三段（10.0.28000）或四段（10.0.28000.0）纯数字
SDK_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?$")


def parse_sdk_version(version: str) -> tuple[int, int, int, int] | None:
    """解析 Windows SDK 版本，返回四段 tuple；非法输入返回 None。

    接受三段（10.0.28000，修订号按 0 处理）或四段（10.0.28000.0）写法，
    便于兼容不同清单/历史写法，并让未来主版本（如 11.x / 12.x）无需改代码。
    """
    match = SDK_VERSION_RE.match(version.strip())
    if not match:
        return None
    major, minor, build, revision = match.groups()
    return int(major), int(minor), int(build), int(revision or 0)


def normalize_sdk_version(version: str) -> str:
    """把三段/四段 SDK 版本规范化为四段形式（三段补 .0）；非法输入抛 ValueError。"""
    parsed = parse_sdk_version(version)
    if parsed is None:
        raise ValueError(f"无效的 Windows SDK 版本号: {version!r}（应形如 10.0.28000.0）")
    return ".".join(str(part) for part in parsed)


def sdk_version_matches(query: str, full_version: str) -> bool:
    """判断用户输入是否匹配某个完整 SDK 版本。

    支持：完整四段版本（10.0.28000.0）、三段前缀（10.0.28000）、任意点分前缀
    （如 10.0，需唯一匹配）与单独的 build 号（28000）；空串不匹配任何版本。
    """
    q = query.strip()
    if not q:
        return False
    if q.isdigit():
        parts = full_version.split(".")
        return len(parts) >= 3 and parts[2] == q
    return full_version == q or full_version.startswith(q + ".")
