#!/usr/bin/env python3
"""mew_lib.py - shared helpers for the methods-experiments-writer skill.

Standard library only. No network access. Nothing is written outside the paths
you pass on the command line.

Provenance is the point of this module: every helper that reads a source file
returns a locator a reviewer can re-open by hand.

    text file   ->  "<path>:<line>"          (1-based line number)
    json config ->  "<path>#/a/b/0/c"        (RFC 6901 JSON pointer)
    log file    ->  "<path>:<line>"          (the exact log line)

Nothing here decides what a number means. It only records where the number was
found and how confident the extraction rule is.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ipynb_checkpoints", "dist", "build",
    ".idea", ".vscode", "site-packages",
}

TEXT_SUFFIXES = {
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".env", ".txt", ".log", ".md", ".rst", ".csv", ".tsv", ".py", ".sh",
    ".bash", ".zsh", ".ipynb", ".tex", ".bib", ".r", ".jl", ".m", ".c",
    ".h", ".cc", ".cpp", ".java", ".go", ".rs", ".js", ".ts", ".yaml5",
    ".dockerfile", ".gitignore", ".mod", ".xml", ".html", ".sql",
}

CONFIG_SUFFIXES = {".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env"}
CODE_SUFFIXES = {".py", ".sh", ".bash", ".r", ".jl", ".m", ".c", ".cc", ".cpp", ".java", ".go", ".rs", ".js", ".ts", ".ipynb"}
LOG_HINTS = ("log", "stdout", "stderr", "train", "run", "output", "console", "terminal")
DATA_HINTS = ("dataset", "data", "split", "corpus", "benchmark", "loader")
PAPER_SUFFIXES = {".pdf", ".tex", ".bib"}
TABLE_SUFFIXES = {".csv", ".tsv", ".xlsx", ".xls"}

# Parameter vocabulary. (canonical, unit, aliases-as-regex)
# Keep aliases lowercase; matching is done on lowercased keys with separators
# normalised to "_".
PARAM_VOCAB = [
    ("learning_rate", "1", r"(^|_)(lr|learn(ing)?_?rate|base_lr|init_lr|peak_lr)(_|$)"),
    ("batch_size", "samples", r"(^|_)(batch_?size|train_batch_?size|micro_?batch|per_device_train_batch_size)(_|$)"),
    ("epochs", "epochs", r"(^|_)(epoch|epochs|num_epochs|n_epochs|max_epochs)(_|$)"),
    ("steps", "steps", r"(^|_)(steps|max_steps|num_steps|train_steps|total_steps|iters|iterations)(_|$)"),
    ("warmup", "steps", r"(^|_)(warmup|warmup_steps|warmup_ratio|warm_up)(_|$)"),
    ("seed", "1", r"(^|_)(seed|random_seed|manual_seed|torch_seed|np_seed|rng_seed)(_|$)"),
    ("weight_decay", "1", r"(^|_)(weight_?decay|wd|wd_?ratio)(_|$)"),
    ("optimizer", "name", r"(^|_)(optim|optimizer|opt_name|optimiser)(_|$)"),
    ("scheduler", "name", r"(^|_)(scheduler|sched|lr_scheduler|lr_sched|schedule)(_|$)"),
    ("momentum", "1", r"(^|_)(momentum|beta1|beta_1|beta2|beta_2)(_|$)"),
    ("dropout", "1", r"(^|_)(dropout|drop_?out|p_drop)(_|$)"),
    ("precision", "name", r"(^|_)(precision|fp16|bf16|amp|mixed_precision|dtype)(_|$)"),
    ("grad_accum", "steps", r"(^|_)(grad_?accum|gradient_accumulation_steps|accum_steps)(_|$)"),
    ("num_gpus", "GPUs", r"(^|_)(num_gpus|n_gpus|gpu_count|world_size|devices|nproc_per_node)(_|$)"),
    ("gpu_model", "name", r"(^|_)(gpu|gpu_model|device_name|accelerator)(_|$)"),
    ("framework_version", "version", r"(^|_)(torch|pytorch|tensorflow|jax|version|pkg_version|framework)(_|$)"),
    ("cuda_version", "version", r"(^|_)(cuda|cuda_version|cudnn)(_|$)"),
    ("python_version", "version", r"(^|_)(python|python_version|py_version)(_|$)"),
    ("split_ratio", "ratio", r"(^|_)(split|split_ratio|train_?val_?test|val_?split|test_?split|val_?size|test_?size|holdout)(_|$)"),
    ("dataset_name", "name", r"(^|_)(dataset|data_?name|dataset_?name|corpus)(_|$)"),
    ("dataset_version", "version", r"(^|_)(dataset_?version|version_tag|data_?version|revision)(_|$)"),
    ("num_samples", "samples", r"(^|_)(num_samples|n_samples|n_rows|rows|train_size|dataset_size|total_samples)(_|$)"),
    ("metric", "name", r"(^|_)(metric|metrics|eval_metric|eval|score)(_|$)"),
    ("repeats", "runs", r"(^|_)(repeat|repeats|n_runs|num_runs|trials|num_seeds)(_|$)"),
    ("threshold", "1", r"(^|_)(threshold|thresholds|tau|cutoff)(_|$)"),
    ("time_step", "s", r"(^|_)(time_?step|dt)(_|$)"),
    ("tolerance", "1", r"(^|_)(tolerance|tol)(_|$)"),
    ("temperature", "°C", r"(^|_)(temp|temperature|calcination_temp|reaction_temp|bath_temp)(_|$)"),
    ("pressure", "MPa", r"(^|_)(pressure|reaction_pressure)(_|$)"),
    ("duration", "h", r"(^|_)(duration|reaction_time|hold_time|stir_time|time)(_|$)"),
    ("concentration", "mol/L", r"(^|_)(conc|concentration|molarity)(_|$)"),
    ("ph", "1", r"(^|_)(ph)(_|$)"),
    ("flow_rate", "h^-1", r"(^|_)(ghsv|whsv|flow_rate|space_velocity)(_|$)"),
    ("heating_rate", "°C/min", r"(^|_)(heating_rate|ramp_rate)(_|$)"),
    ("purity", "%", r"(^|_)(purity)(_|$)"),
    ("mass", "g", r"(^|_)(mass|weight)(_|$)"),
    ("volume", "mL", r"(^|_)(volume|vol)(_|$)"),
    ("voltage", "kV", r"(^|_)(voltage|kv)(_|$)"),
    ("current", "mA", r"(^|_)(current|ma)(_|$)"),
    ("significance_level", "1", r"(^|_)(alpha|p_value|significance_level)(_|$)"),
]

ZH_PARAM_VOCAB = [
    ("learning_rate", "1", r"学习率"),
    ("batch_size", "samples", r"批(?:次|量)?大小"),
    ("epochs", "epochs", r"训练轮[次数]|轮[次数]|迭代轮[次数]"),
    ("steps", "steps", r"(?:总|训练|迭代)?步数"),
    ("warmup", "steps", r"预热(?:步数|比例)?"),
    ("seed", "1", r"(?:划分|切分|训练|运行|实验|随机)?种子"),
    ("weight_decay", "1", r"权重衰减"),
    ("optimizer", "name", r"优化器"),
    ("scheduler", "name", r"(?:学习率)?调度器?"),
    ("momentum", "1", r"动量"),
    ("dropout", "1", r"丢弃率|失活率"),
    ("precision", "name", r"(?:混合)?精度"),
    ("grad_accum", "steps", r"梯度累积(?:步数)?"),
    ("num_gpus", "GPUs", r"(?:显卡|加速卡|GPU|设备)(?:数|数量)"),
    ("gpu_model", "name", r"显卡|加速卡|硬件"),
    ("split_ratio", "ratio", r"(?:划分|切分)(?:比例)?"),
    ("num_samples", "samples", r"(?:样本|数据)(?:数|量|规模)"),
    ("metric", "name", r"(?:评价|评估)?指标"),
    ("repeats", "runs", r"重复次数|独立运行"),
    ("threshold", "1", r"阈值|(?:收敛)?容差"),
    ("time_step", "s", r"时间步长|步长"),
    ("temperature", "°C", r"(?:煅烧|反应|水浴|干燥|退火|测试|实际)?温度"),
    ("pressure", "MPa", r"(?:反应|工作|系统|实际)?压力"),
    ("duration", "h", r"(?:反应|保温|搅拌|煅烧|干燥|测试|运行)?时间|时长"),
    ("concentration", "mol/L", r"(?:前驱体|溶液|质量|摩尔)?浓度"),
    ("ph", "1", r"(?i)^ph$|酸碱度"),
    ("flow_rate", "h^-1", r"空速|流速|流量"),
    ("heating_rate", "°C/min", r"升温速率|降温速率"),
    ("purity", "%", r"纯度"),
    ("mass", "g", r"质量|称取量"),
    ("volume", "mL", r"体积"),
    ("voltage", "kV", r"(?:管)?电压"),
    ("current", "mA", r"(?:管)?电流"),
    ("significance_level", "1", r"显著性水平"),
]

NUM_RE = re.compile(
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?"
)


# ---------------------------------------------------------------------------
# io helpers
# ---------------------------------------------------------------------------

def ensure_dir(path):
    if path:
        os.makedirs(path, exist_ok=True)
    return path


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text(path, max_bytes=4_000_000):
    """Return decoded text, or None when the file is binary / too large.

    Binary is decided by NUL bytes in the first 8 KiB, not by suffix: a .log
    can be binary and a .bin can be a text table.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size > max_bytes:
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
            if b"\x00" in head:
                return None
            rest = f.read()
    except OSError:
        return None
    data = head + rest
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def load_json(path):
    txt = read_text(path)
    if txt is None:
        return None
    try:
        return json.loads(txt)
    except ValueError:
        return None


def write_json(path, obj):
    ensure_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.write("\n")
    os.replace(tmp, path)


def write_text(path, text):
    ensure_dir(os.path.dirname(path))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


# ---------------------------------------------------------------------------
# locators
# ---------------------------------------------------------------------------

class LineIndex:
    """Map a character offset to a 1-based line number, cheaply."""

    __slots__ = ("_starts", "text")

    def __init__(self, text):
        self.text = text
        starts = [0]
        find = text.find
        i = 0
        while True:
            i = find("\n", i)
            if i < 0:
                break
            i += 1
            starts.append(i)
        self._starts = starts

    def line_of(self, offset):
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def line_text(self, lineno):
        if 1 <= lineno <= len(self._starts):
            start = self._starts[lineno - 1]
            end = self._starts[lineno] - 1 if lineno < len(self._starts) else len(self.text)
            return self.text[start:end].rstrip("\r")
        return ""


def json_pointer(parts):
    """RFC 6901 pointer from a list of path segments."""
    out = []
    for p in parts:
        out.append(str(p).replace("~", "~0").replace("/", "~1"))
    return "#/" + "/".join(out) if out else "#"


# ---------------------------------------------------------------------------
# config parsing (json / yaml-subset / toml / ini / env)
# ---------------------------------------------------------------------------

def _yaml_scalar(raw):
    v = raw.strip()
    if v == "" or v in ("~", "null", "Null", "NULL"):
        return None
    if v in ("true", "True", "TRUE", "yes", "on"):
        return True
    if v in ("false", "False", "FALSE", "no", "off"):
        return False
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_yaml_scalar(x) for x in inner.split(",")]
    try:
        if re.fullmatch(r"[-+]?\d+", v):
            return int(v)
        if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", v):
            return float(v)
    except ValueError:
        pass
    return v


def _strip_yaml_comment(raw):
    """Strip inline YAML `# ...` comments outside single or double quotes."""
    in_sq = False
    in_dq = False
    escaped = False
    for i, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if in_dq and ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if i == 0 or raw[i - 1].isspace():
                return raw[:i]
    return raw


def parse_yaml(text):
    """Minimal indentation-based YAML reader.

    Handles nested mappings, scalars, inline comments, inline lists and block
    lists of scalars. It does NOT handle anchors, multi-document streams, block
    scalars or flow mappings - on those a config file falls back to the raw
    line scanner, and the ledger says so through method="raw_line". PyYAML is
    used when present.
    """
    try:  # prefer a real parser when the image ships one
        import yaml  # type: ignore

        class ScientificSafeLoader(yaml.SafeLoader):
            pass

        # PyYAML's YAML 1.1 resolver leaves bare values such as 3e-4 as strings.
        ScientificSafeLoader.add_implicit_resolver(
            "tag:yaml.org,2002:float",
            re.compile(r"\A[-+]?(?:\d+(?:\.\d*)?|\.\d+)[eE][-+]?\d+\Z"),
            "-+0123456789.",
        )
        return yaml.load(text, Loader=ScientificSafeLoader)
    except Exception:
        pass

    root = {}
    # stack entries: (indent, container, parent_dict, parent_key)
    stack = [(-1, root, None, None)]
    for raw in text.splitlines():
        stripped_comment = _strip_yaml_comment(raw)
        if not stripped_comment.strip():
            continue
        indent = len(stripped_comment) - len(stripped_comment.lstrip(" "))
        line = stripped_comment.strip()
        if line.startswith("- "):
            item = _yaml_scalar(line[2:])
            while len(stack) > 1 and indent < stack[-1][0]:
                stack.pop()
            top_indent, top_obj, p_dict, p_key = stack[-1]
            if isinstance(top_obj, dict) and not top_obj and p_dict is not None and p_key is not None and indent >= top_indent:
                lst = [item]
                p_dict[p_key] = lst
                stack[-1] = (indent, lst, p_dict, p_key)
            elif isinstance(top_obj, list) and indent >= top_indent:
                top_obj.append(item)
            continue
        if ":" not in line:
            continue
        key, _, rest = line.partition(":")
        key = key.strip().strip("\"'")
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not isinstance(parent, dict):
            continue
        if rest.strip() == "":
            child = {}
            parent[key] = child
            stack.append((indent, child, parent, key))
        else:
            parent[key] = _yaml_scalar(rest)
    return root


def parse_toml(text):
    try:
        import tomllib
        return tomllib.loads(text)
    except Exception:
        pass
    root = {}
    cur = root
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = root
            for part in line[1:-1].split("."):
                cur = cur.setdefault(part.strip(), {})
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            cur[k.strip()] = _yaml_scalar(v)
    return root


def parse_ini(text):
    root = {}
    cur = root
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = root.setdefault(line[1:-1].strip(), {})
            continue
        if "=" in line or ":" in line:
            sep = "=" if "=" in line else ":"
            k, _, v = line.partition(sep)
            cur[k.strip()] = _yaml_scalar(v)
    return root


def parse_env(text):
    root = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:]
        if "=" in line:
            k, _, v = line.partition("=")
            root[k.strip()] = _yaml_scalar(v)
    return root


def load_structured(path, text):
    """Parse a config file by suffix; return (object, parser_name) or (None, None)."""
    low = path.lower()
    if low.endswith(".json"):
        try:
            return json.loads(text), "json"
        except ValueError:
            return None, None
    if low.endswith(".jsonl"):
        items = []
        for raw in text.splitlines():
            s = raw.strip()
            if not s:
                continue
            try:
                items.append(json.loads(s))
            except ValueError:
                continue
            if len(items) >= 200:
                break
        return (items, "jsonl") if items else (None, None)
    if low.endswith((".yaml", ".yml")):
        try:
            obj = parse_yaml(text)
            return (obj, "yaml") if isinstance(obj, (dict, list)) else (None, None)
        except Exception:
            return None, None
    if low.endswith(".toml"):
        try:
            return parse_toml(text), "toml"
        except Exception:
            return None, None
    if low.endswith((".ini", ".cfg", ".conf")):
        return parse_ini(text), "ini"
    if low.endswith(".env") or os.path.basename(low) in (".env", "env"):
        return parse_env(text), "env"
    return None, None


def flatten(obj, prefix=(), out=None, max_items=2000):
    """Flatten nested containers into [(dotted_key, value, pointer_parts)]."""
    if out is None:
        out = []
    if len(out) >= max_items:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                flatten(v, prefix + (k,), out, max_items)
            else:
                out.append((".".join(str(p) for p in prefix + (k,)), v, prefix + (k,)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, (dict, list)):
                flatten(v, prefix + (i,), out, max_items)
            else:
                out.append((".".join(str(p) for p in prefix + (i,)), v, prefix + (i,)))
    return out


# ---------------------------------------------------------------------------
# numbers and names
# ---------------------------------------------------------------------------

_UNIT_RE = re.compile(
    r"^\s*(%|percent|s|sec|secs|seconds|ms|min|mins|minutes|h|hr|hrs|hours|"
    r"kb|mb|gb|tb|k|m|b|gpus?|cpus?|cores?|steps?|iters?|epochs?|samples?|"
    r"tokens?|images?|px|dpi|mm|cm|nm|um|ev|kv|v|w|kw|kwh|usd|rmb|cny)\b",
    re.I,
)


def norm_number(value):
    """Turn a value from a file into a float, or None.

    1e-4 -> 0.0001, "3,000" -> 3000.0, "80%" -> 80.0, 32 -> 32.0,
    "0.5 " -> 0.5, "1.5x" -> 1.5. Percentages keep their scale: the caller
    decides whether 0.8 and 80% are the same fact.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    s = value.strip().replace(",", "").replace("−", "-")
    m = NUM_RE.match(s)
    if not m:
        return None
    token = m.group(0)
    rest = s[m.end():]
    if rest.strip() and not _UNIT_RE.match(rest) and not rest.strip().startswith(("x", "X", "*")):
        # "v1.2.3" or "a100" style - not a bare measurement
        if re.match(r"^[\w.\-]", rest.strip()):
            return None
    try:
        return float(token)
    except ValueError:
        return None


def same_number(a, b, rel=1e-9):
    if a is None or b is None:
        return False
    if a == b:
        return True
    scale = max(abs(a), abs(b), 1e-12)
    return abs(a - b) / scale <= rel


_DATASET_SCOPE = re.compile(r"(^|_)(data|dataset|corpus|benchmark)(_|$)")
_ZH_DATASET_SCOPE = re.compile(r"数据|数据集|语料")
_SPLIT_LEAVES = {"train", "val", "valid", "validation", "test", "dev", "holdout"}


def canonical_param(dotted_key):
    """Return (canonical_name, unit) for a config key, or (None, None).

    The parent path matters: `data.version` is a dataset version, not a
    framework version, and `data.train` is a split ratio, not a column name.
    Reading only the leaf silently files both of them under the wrong name.
    """
    full = str(dotted_key)
    leaf = full.split(".")[-1]
    key = re.sub(r"[^a-z0-9]+", "_", leaf.lower()).strip("_")
    # A baseline version is not a runtime version. Both leaves read "version",
    # and filing v0.9 of a baseline under `runtime` sends a reader looking at
    # the wrong part of the pipeline.
    if re.search(r"baseline|基线", full, re.I):
        if "version" in key or "版本" in leaf or re.fullmatch(r"v?\d+[.\d]*", str(dotted_key)):
            return "baseline_version", "version"
        return "baseline_statement", ""
    if _DATASET_SCOPE.search(re.sub(r"[^a-z0-9]+", "_", full.lower())) or _ZH_DATASET_SCOPE.search(full):
        if "seed" in key or "种子" in leaf:
            return "seed", "1"
        if leaf.lower() in _SPLIT_LEAVES or re.search(r"split|ratio", key) or re.search(r"划分|切分|训练集|验证集|测试集", leaf):
            return "split_ratio", "ratio"
        if "version" in key or key in ("tag", "revision") or "版本" in leaf:
            return "dataset_version", "version"
        if re.search(r"(name|dataset)$", key) or re.search(r"名称|数据集", leaf):
            return "dataset_name", "name"
        if re.search(r"(size|samples|count|rows|n)$", key) or re.search(r"样本|规模|数量|条数", leaf):
            return "num_samples", "samples"
    for canon, unit, pattern in ZH_PARAM_VOCAB:
        if re.search(pattern, leaf):
            return canon, unit
    for canon, unit, pattern in PARAM_VOCAB:
        if re.search(pattern, key):
            return canon, unit
    return None, None


def param_leaf(dotted_key):
    """The leaf of a key, normalised while preserving Unicode word characters."""
    leaf = str(dotted_key).split(".")[-1]
    return re.sub(r"[^\w]+", "_", leaf.lower()).strip("_")


def is_simulation(contract):
    discipline = contract.get("discipline") or (contract.get("extra") or {}).get("discipline")
    return str(discipline).strip().lower() in {
        "simulation", "numerical simulation", "numerical_simulation", "数值模拟", "数值仿真",
    }


_EXP_DISCIPLINE_RE = re.compile(
    r"experimental|wet[- ]?lab|chem(?:istry|ical)|materials?(?:\s+science)?|"
    r"biolog|biochem|catalys|synthes|clinical|"
    r"实验|湿实验|化学|化工|化学工程|材料|生物|催化|合成|临床",
    re.I,
)
_ML_DISCIPLINE_RE = re.compile(
    r"machine\s+learning|\bml\b|deep\s+learning|computational|机器学习|深度学习|计算",
    re.I,
)


def is_experimental(contract):
    if is_simulation(contract):
        return False
    discipline = str(contract.get("discipline") or (contract.get("extra") or {}).get("discipline") or "").strip()
    if not discipline:
        return False
    if _ML_DISCIPLINE_RE.search(discipline):
        return False
    return bool(_EXP_DISCIPLINE_RE.search(discipline))


def normalize_language(val):
    if not isinstance(val, str):
        return None
    low = val.strip().lower()
    if low in ("zh", "zh-cn", "zh_cn", "zh-hans", "chinese", "中文"):
        return "zh"
    if low in ("en", "en-us", "en_us", "english", "英文"):
        return "en"
    return None


_CONTRACT_META_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "fields", "description", "title", "additionalProperties", "artifacts",
}


def parse_output_contract(raw):
    """Normalise list / string / flat dict / JSON-Schema output_contract into {field: spec}."""
    out = {}
    if isinstance(raw, str):
        s = raw.strip()
        if s:
            out[s] = ""
        return out
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out[item.strip()] = ""
            elif isinstance(item, dict):
                name = item.get("name") or item.get("key") or item.get("field")
                if isinstance(name, str) and name.strip():
                    out[name.strip()] = item.get("description") or item
        return out
    if isinstance(raw, dict):
        props = raw.get("properties")
        if isinstance(props, dict) and props:
            req = raw.get("required")
            if isinstance(req, list) and req:
                for name in req:
                    if isinstance(name, str) and name.strip():
                        out[name.strip()] = props.get(name, "")
                for name, spec in props.items():
                    if name not in out:
                        out[name] = spec
            else:
                for name, spec in props.items():
                    out[name] = spec
        fields = raw.get("fields")
        if isinstance(fields, list):
            for item in fields:
                if isinstance(item, str) and item.strip():
                    out.setdefault(item.strip(), "")
        elif isinstance(fields, dict):
            for name, spec in fields.items():
                out[name] = spec
        for name, spec in raw.items():
            if name not in _CONTRACT_META_KEYS and name not in out:
                out[name] = spec
        if not out:
            req = raw.get("required")
            if isinstance(req, list):
                for name in req:
                    if isinstance(name, str) and name.strip():
                        out[name.strip()] = ""
    return out


AUTHOR_QUESTION_RE = re.compile(
    r"^\s*(?:[-*]\s+)?\*\*TO-CONFIRM \[(steps|setup|params|datasets|baselines|repro|limitations)\]"
    r"\s+[—-]\s+([^*\n]+)\*\*\s*(.+)$", re.I | re.S,
)


def draft_questions(draft):
    """Recover questions intentionally left open in the draft."""
    items = []
    for block in re.split(r"\n\s*\n", draft or ""):
        match = AUTHOR_QUESTION_RE.fullmatch(block)
        if match:
            items.append({
                "id": "draft_question_%d" % (len(items) + 1),
                "element": match[1].lower(),
                "severity": "important",
                "what": match[3].strip(),
                "title": match[2].strip().rstrip("."),
            })
    return items


def parameter_identity(name):
    """Keep explicit seed scopes distinct when comparing claims with evidence."""
    canon, _ = canonical_param(name)
    key = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
    if canon == "seed" and (
        re.search(r"(?:^|_)(split|dataset|data)(?:_|$)", key)
        or re.search(r"划分|切分|数据集?", str(name))
    ):
        return "split_seed"
    return canon or param_leaf(name) or str(name).split(".")[-1].strip().lower()


# What a parameter acts on, by canonical meaning. The source column already says
# where a value was found; repeating the filename there would waste the one
# column a reader uses to work out which part of the pipeline to change.
TARGET_BY_CANON = {
    "learning_rate": "optimiser",
    "weight_decay": "optimiser",
    "optimizer": "optimiser",
    "momentum": "optimiser",
    "grad_accum": "optimiser step",
    "warmup": "LR schedule",
    "scheduler": "LR schedule",
    "batch_size": "dataloader",
    "epochs": "training loop",
    "steps": "training loop",
    "precision": "autocast context",
    "dropout": "model",
    "seed": "RNG",
    "repeats": "evaluation",
    "gpu_model": "hardware",
    "num_gpus": "hardware",
    "cuda_version": "runtime",
    "framework_version": "runtime",
    "python_version": "runtime",
    "dataset_name": "data",
    "dataset_version": "data",
    "split_ratio": "data",
    "num_samples": "data",
    "metric": "evaluation",
    "threshold": "evaluation",
    "time_step": "discretization",
    "tolerance": "convergence",
    "temperature": "reaction/process",
    "pressure": "reaction/process",
    "duration": "reaction/process",
    "concentration": "preparation",
    "ph": "preparation",
    "flow_rate": "reaction/process",
    "heating_rate": "thermal treatment",
    "purity": "reagents",
    "mass": "preparation",
    "volume": "preparation",
    "voltage": "instrument",
    "current": "instrument",
    "significance_level": "statistics",
    "baseline_version": "comparison",
    "baseline_statement": "comparison",
}


_PARENT_TARGETS = {
    "model": "model",
    "arch": "model",
    "net": "model",
    "network": "model",
    "train": "training loop",
    "trainer": "training loop",
    "training": "training loop",
    "optim": "optimiser",
    "optimizer": "optimiser",
    "data": "data",
    "dataset": "data",
    "eval": "evaluation",
    "evaluation": "evaluation",
    "test": "evaluation",
    "experiment": "experiment",
    "exp": "experiment",
    "run": "experiment",
    "solver": "solver",
    "sim": "solver",
    "simulation": "solver",
    "mesh": "discretization",
    "grid": "discretization",
}


def target_of(name, fallback=""):
    """Semantic target for a parameter name, or the fallback when unknown."""
    canon, _ = canonical_param(name)
    if canon and canon in TARGET_BY_CANON:
        return TARGET_BY_CANON[canon]
    leaf = param_leaf(name)
    if re.search(r"(count|rows|samples)$", leaf):
        return "data"
    if re.search(r"(started_at|timestamp|finished_at)$", leaf):
        return "run metadata"
    if "version" in leaf:
        return "runtime"
    parts = [re.sub(r"[^a-z0-9]+", "_", p.lower()).strip("_") for p in str(name).split(".")[:-1]]
    for p in reversed(parts):
        if p in _PARENT_TARGETS:
            return _PARENT_TARGETS[p]
    return fallback or "-"


def looks_like_param_key(dotted_key):
    canon, _ = canonical_param(dotted_key)
    return canon is not None


def fmt_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if v is None:
        return "null"
    return str(v)


def snippet(text, limit=160):
    s = re.sub(r"\s+", " ", str(text)).strip()
    return s[:limit] + ("..." if len(s) > limit else "")


def norm_path_for_report(path, roots):
    """Make a locator readable by stripping the longest matching root prefix."""
    best = path
    for root in roots:
        try:
            rel = os.path.relpath(path, root)
        except ValueError:
            continue
        if not rel.startswith(".."):
            if len(rel) < len(best):
                best = rel.replace(os.sep, "/")
    return best


# ---------------------------------------------------------------------------
# evidence ledger
# ---------------------------------------------------------------------------

_QUALIFIER_PREFIX_RE = re.compile(r"^(?:actual_|measured_|configured_|target_|实际|目标|设定|原)")


def _conflict_leaf(name):
    leaf = param_leaf(name)
    stripped = _QUALIFIER_PREFIX_RE.sub("", leaf)
    return stripped or leaf


class Ledger:
    """Append-only evidence ledger with stable E-ids and no silent duplicates."""

    def __init__(self):
        self.rows = []
        self._seen = {}
        self.same_file_variants = []

    def add(self, *, kind, name, value, source_file, source_locator,
            unit="", applies_to="", method="", confidence="high",
            status="ok", note="", overrides_config_value=None):
        key = (kind, name, fmt_value(value), source_file, source_locator)
        if key in self._seen:
            return self._seen[key]
        eid = "E%04d" % (len(self.rows) + 1)
        row = {
            "eid": eid,
            "kind": kind,
            "name": name,
            "value": value,
            "display": fmt_value(value),
            "unit": unit,
            "applies_to": applies_to,
            "source_file": source_file,
            "source_locator": source_locator,
            "method": method,
            "confidence": confidence,
            "status": status,
            "note": note,
            "cited_in_draft": False,
            "used_evidence_in_draft": None,
        }
        if overrides_config_value is not None:
            row["overrides_config_value"] = overrides_config_value
        self.rows.append(row)
        self._seen[key] = eid
        return eid

    def get(self, eid):
        for r in self.rows:
            if r["eid"] == eid:
                return r
        return None

    def mark_conflicts(self, rel_tol=1e-9):
        """Flag rows that are the same parameter with different numbers.

        Grouping is by (canonical meaning, leaf key), not by canonical meaning
        alone: `experiment.seed` and `data.split_seed` are two different seeds,
        and calling that a conflict would train the reader to ignore real ones.
        Return unexplained conflicts and documented overrides separately.
        """
        by_name = {}
        for r in self.rows:
            if not _is_param_row(r):
                continue
            leaf = _conflict_leaf(r["name"])
            key = (parameter_identity(r["name"]), leaf)
            context = r.get("context") or {}
            if isinstance(context, dict) and context:
                key += (tuple(context.get(k, "") for k in ("subject", "population", "metric", "statistic")),)
            by_name.setdefault(key, []).append(r)
        conflicts, overrides = [], []
        self.same_file_variants = []
        for key, rows in by_name.items():
            nums = [(r, norm_number(r["value"])) for r in rows]
            have = [(r, n) for r, n in nums if n is not None]
            if len(have) < 2:
                continue
            base_r, base_v = have[0]
            differ = [(r, n) for r, n in have[1:] if not same_number(base_v, n, rel_tol)]
            if differ:
                group = [r for r, _ in have]
                unique_files = {r["source_file"] for r in group}
                if len(unique_files) < 2:
                    self.same_file_variants.append({
                        "parameter": "%s (%s)" % (key[0], key[1]) if key[0] != key[1] else key[0],
                        "source_file": next(iter(unique_files)),
                        "eids": [r["eid"] for r in group],
                        "values": [
                            {"eid": r["eid"], "value": r["display"], "source": r["source_locator"]}
                            for r in group
                        ],
                    })
                    continue
                logged = next((r for r in group if "overrides_config_value" in r), None)
                if logged:
                    old = norm_number(logged["overrides_config_value"])
                    actual = norm_number(logged["value"])
                    defaults = [r for r, n in have if r["kind"] in ("config_value", "code_default")
                                and same_number(old, n, rel_tol)]
                    if any(r["kind"] == "config_value" for r in defaults):
                        overrides.append({
                            "parameter": key[1],
                            "runtime_eid": logged["eid"],
                            "runtime_value": logged["display"],
                            "runtime_source": logged["source_locator"],
                            "configured_value": logged["overrides_config_value"],
                            "config_eids": [r["eid"] for r in defaults if r["kind"] == "config_value"],
                        })
                        if all(r in defaults or (r["kind"] == "log_value" and same_number(n, actual, rel_tol))
                               for r, n in have):
                            continue
                for r in group:
                    r["status"] = "conflict"
                    r["note"] = (r.get("note") or "") + (
                        " | same parameter also appears with a different value in: "
                        + ", ".join(x["source_locator"] for x in group if x is not r)
                    ).strip()
                conflicts.append({
                    "parameter": "%s (%s)" % (key[0], key[1]) if key[0] != key[1] else key[0],
                    "eids": [r["eid"] for r in group],
                    "values": [
                        {"eid": r["eid"], "value": r["display"], "source": r["source_locator"]}
                        for r in group
                    ],
                    "question": (
                        "Which source is authoritative for '%s'? %s "
                        "Report both until the author confirms; do not pick one silently."
                        % (key[1], "; ".join(
                            "%s says %s (%s)" % (r["eid"], r["display"], r["source_locator"])
                            for r in group))
                    ),
                })
        return conflicts, overrides

    def to_dict(self):
        return {
            "schema": "mew-evidence-ledger/v1",
            "storage_convention": {
                "text_file": "<path>:<line> (1-based)",
                "json_config": "<path>#/<json-pointer>",
                "log_file": "<path>:<line> (the exact log line)",
                "pdf_file": "<path>#page=N:LN (physical page and extracted line, both 1-based)",
                "pdf_quote": "quote_start:quote_end are 0-based character offsets in the cached page text",
            },
            "rows": self.rows,
        }


def _is_param_row(row):
    if row.get("method") == "measurement_re":
        return False
    if row.get("kind") in ("config_value", "code_default", "log_value", "paper_statement", "table_fact"):
        if canonical_param(row.get("name"))[0]:
            return True
    return False


def is_binary_path(path):
    ext = os.path.splitext(path)[1].lower()
    return ext not in TEXT_SUFFIXES and ext not in {".pdf"}
