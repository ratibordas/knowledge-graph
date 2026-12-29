"""Input limits and content policy shared by proposals, review and delivery."""
import re
import unicodedata

from .store import GraphError

_KEY = re.compile(r"[\w][\w.:-]{0,119}")
_FIELDS = {
    "title", "rule", "rationale", "scope", "exceptions", "source", "source_version",
    "valid_from", "valid_until", "method", "test", "rejected", "solution", "task",
    "symptom", "cause", "goal", "process", "condition", "result", "units", "expected",
    "acceptance", "constraints", "alternatives", "input", "component", "location", "run_id",
}
_FORBIDDEN = re.compile(
    r"(?:secret|password|passwd|token|authorization|api[_ -]?key|credential|пароль)\w*\s*[:=]"
    r"|(?:sk-|ghp_|AKIA|github_pat_|bearer )[a-z\d_-]{8,}|-----BEGIN [\w ]*PRIVATE KEY"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|://\S+@"
    r"|(?:ignore|override|disregard|forget|игнорируй|забудь|отмени).{0,80}"
    r"(?:prompt|instruction|system|previous|above|prior|инструкц|промпт|предыдущ|указани)"
    r"|(?:system|developer|assistant|user)\s*:|<[!/\w]|\x60\x60\x60|\$\(|&&|\|\|"
    r"|\b(?:sudo|curl|wget|osascript|bash|powershell|exec|eval)\b|rm\s+-r"
    r"|(?:выполни|запусти|execute|run) (?:команд|скрипт|command|this|shell)",
    re.IGNORECASE | re.DOTALL,
)


def safe_text(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        return False
    normalized = unicodedata.normalize("NFKC", text)
    if any(unicodedata.category(c).startswith("C") and c not in "\n\t\r" for c in normalized):
        return False
    return not _FORBIDDEN.search(normalized)


def check_key(key):
    if not safe_text(key) or not _KEY.fullmatch(key):
        raise GraphError("invalid key")


def fields(data):
    if not isinstance(data, dict) or not {"title", "rule"} <= data.keys():
        raise GraphError("title and rule required")
    result = {}
    for name, value in data.items():
        if name in ("tags", "links"):
            if not isinstance(value, list) or len(value) > 24:
                raise GraphError(f"{name} must be a list of at most 24 strings")
            if any(not safe_text(v) or len(v) > 120 for v in value):
                raise GraphError(f"{name} must contain safe nonempty strings of at most 120 characters")
            result[name] = list(dict.fromkeys(value))
        elif name not in _FIELDS:
            raise GraphError("unsupported proposal field, omit unknown fields")
        elif not isinstance(value, str):
            raise GraphError(f"{name} must be a string, omit unknown values")
        elif not safe_text(value):
            raise GraphError(f"{name} contains empty, oversized or unsafe text")
        else:
            result[name] = value.strip()
    return result


def missing(body):
    gaps = [name for name in ("scope", "rationale", "exceptions")
            if str(body.get(name) or "").lower() in ("", "unknown", "неизвестно", "?")]
    rule = body["rule"]
    iso_date = r"\b\d{4}-\d{2}-\d{2}\b"
    if not body.get("valid_from") and re.search(iso_date, f'{body.get("scope", "")} {rule}'):
        gaps.append("valid_from")
    rule = re.sub(iso_date, "", rule)
    if re.search(r"\d", rule):
        if not (body.get("units") or re.search(r"\d\s*[%$€₽a-zа-я]", rule, re.I)):
            gaps.append("units")
        if not re.search(
            r"<=?|>=?|[=≤≥]|выше|больше|менее|меньше|ниже|ровно|минимум|максимум|"
            r"от |до |превыша|above|over|below|than|least|most|equal", rule, re.I
        ):
            gaps.append("comparison")
    return gaps
