"""Parse operating system + version and browser + version from HTTP User-Agent."""

import re


def _trim_version(ver: str) -> str:
    parts = [p for p in ver.strip().split(".") if p]
    while len(parts) > 2 and parts[-1] == "0":
        parts.pop()
    return ".".join(parts[:3])


def parse_os(user_agent: str | None) -> str:
    ua = user_agent or ""
    if not ua:
        return "未知系统"

    m = re.search(r"Windows NT ([\d.]+)", ua)
    if m:
        nt = m.group(1)
        mapping = {
            "10.0": "Windows 10/11",
            "6.3": "Windows 8.1",
            "6.2": "Windows 8",
            "6.1": "Windows 7",
        }
        return mapping.get(nt, f"Windows NT {nt}")

    m = re.search(r"iPhone OS (\d+)[._](\d+)(?:[._](\d+))?", ua)
    if m:
        ver = _trim_version(".".join(g for g in m.groups() if g))
        return f"iOS {ver}"

    m = re.search(r"iPad; CPU OS (\d+)[._](\d+)(?:[._](\d+))?", ua)
    if m:
        ver = _trim_version(".".join(g for g in m.groups() if g))
        return f"iPadOS {ver}"

    m = re.search(r"Mac OS X (\d+)[._](\d+)(?:[._](\d+))?", ua)
    if m:
        ver = _trim_version(".".join(g for g in m.groups() if g))
        return f"macOS {ver}"

    m = re.search(r"HarmonyOS\s*([\d.]+)", ua, re.I)
    if m:
        return f"HarmonyOS {_trim_version(m.group(1))}"

    m = re.search(r"Android\s*([\d.]+)", ua)
    if m:
        return f"Android {_trim_version(m.group(1))}"

    if "Ubuntu" in ua:
        return "Ubuntu Linux"
    if "Linux" in ua:
        return "Linux"
    return "未知系统"


def parse_browser(user_agent: str | None) -> str:
    ua = user_agent or ""
    if not ua:
        return "未知浏览器"

    patterns = [
        (r"wxwork/([\d.]+)", "企业微信"),
        (r"MicroMessenger/([\d.]+)", "微信"),
        (r"DingTalk/([\d.]+)", "钉钉"),
        (r"Edg(?:A|iOS)?/([\d.]+)", "Edge"),
        (r"OPR/([\d.]+)", "Opera"),
        (r"QQBrowser/([\d.]+)", "QQ 浏览器"),
        (r"UCBrowser/([\d.]+)", "UC 浏览器"),
        (r"(?:Firefox|FxiOS)/([\d.]+)", "Firefox"),
        (r"(?:Chrome|CriOS)/([\d.]+)", "Chrome"),
        (r"Version/([\d.]+).*Safari/", "Safari"),
        (r"Safari/([\d.]+)", "Safari"),
        (r"curl/([\d.]+)", "curl"),
        (r"python-httpx/([\d.]+)", "Python httpx"),
        (r"python-requests/([\d.]+)", "Python requests"),
    ]
    for pat, label in patterns:
        m = re.search(pat, ua)
        if m:
            return f"{label} {_trim_version(m.group(1))}"
    return ua[:60]
