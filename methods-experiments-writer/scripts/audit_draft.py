#!/usr/bin/env python3
"""audit_draft.py - step 5..6 of the methods-experiments-writer skill.

Checks a draft against the evidence ledger:

  1. every number in the prose traces to an eid that the same sentence cites
  2. a parameter table, if present, agrees with the ledger value by value
  3. the six mandated elements are actually covered
  4. the reproducibility checklist is stated, not implied
  5. limitations name a concrete failure scenario instead of a platitude

    python3 scripts/audit_draft.py --draft work/draft.md --work work
    python3 scripts/audit_draft.py --draft work/draft.md --work work --strict

Writes work/audit.json and work/audit.md. With --strict it exits 1 when any
number is unsourced, so a caller can gate the emit step on it.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mew_lib as L  # noqa: E402
from add_evidence import _resolve_source_lines  # noqa: E402

EID_RE = re.compile(r"\[(E\d{4})\]")


def expand_citation_lists(text):
    """Normalize simple bracketed lists for the existing single-ID audits."""
    return re.sub(r"\[(E\d{4}(?:\s*[,，]\s*E\d{4})+)\]",
                  lambda m: "".join(f"[{eid}]" for eid in re.findall(r"E\d{4}", m[1])), text)
TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?(?:%|[KMB])?(?![A-Za-z0-9_]|\.\d)"
)
VERSION_RE = re.compile(r"\bv?(\d+\.\d+(?:\.\d+)*)\b")
DOCREF_RE = re.compile(
    r"(?:Fig(?:ure)?|Tab(?:le)?|Sec(?:tion)?|Eq(?:uation)?|Algorithm|Step|Appendix|"
    r"图|表|节|式|算法|步骤)\s*\.?\s*\d+(?:[.\-]\d+)*",
    re.I,
)
CITEBRACKET_RE = re.compile(r"\[\d+(?:\s*[,-]\s*\d+)*\]")
FENCE_RE = re.compile(r"```.*?```", re.S)
# Version strings and dates are numbers too, but they are not measurements: they
# are audited as strings against the ledger, and masked before the numeric scan
# so that "v1.2" does not leak a bare "2" into the parameter audit.
VERSION_SPAN_RE = re.compile(
    r"\bv\d+\.\d+(?:\.\d+)*\b|\b\d+\.\d+\.\d+(?:\.\d+)*\b"
    r"|(?<=CUDA )\d+\.\d+\b|(?<=version )\d+\.\d+\b",
    re.I,
)
DATE_RE = re.compile(
    r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"
)

ELEMENT_SPECS = {
    "steps": {
        "label": "ordered procedure",
        "pieces": {
            "procedure": r"(?:划分|预处理|训练|求解|执行|split|preprocess|train|fit|solve|compute|procedure)",
            "output_or_evaluation": r"(?:输出|记录|评估|计算|output|produces?|yields?|evaluate|measur|records?)",
        },
    },
    "setup": {
        "label": "experimental setup",
        "pieces": {
            "hardware": r"(?:GPU|显卡|加速卡|CPU|CPU cores?|内存|RAM|VRAM|显存|NVIDIA|A100|H100|V100|RTX)",
            "software_versions": r"(?:CUDA|cuDNN|PyTorch|torch|TensorFlow|JAX|Python|驱动|driver|版本|version|==)",
            "random_seed": r"(?:随机种子|seed|种子|random_state)",
        },
    },
    "params": {
        "label": "parameters",
        "pieces": {
            "values_described": r"(?:\|\s*[^|\n]+\|\s*[-+]?\d|\d+(?:\.\d+)?\s*(?:epochs?|steps?|轮|步|°C|℃|MPa|kPa|mol/L|mmol/L|mg|g|mL|kV|mA|h|min|rpm|h\^-1)\b|pH\s*[=:：]?\s*\d|(?:参数|容差|步长|学习率|温度|压力|浓度|parameter|tolerance|time step|learning rate|temperature|pressure)[^\n。]{0,30}\d)",
        },
    },
    "datasets": {
        "label": "datasets and splits",
        "pieces": {
            "dataset_named": r"(?:数据集|dataset|corpus|benchmark)",
            "version_stated": r"(?:版本|version|release|tag|revision|v\d+\.\d+)",
            "split_ratios": r"(?:划分|切分|split|训练集|验证集|测试集|train.{0,6}val.{0,6}test|hold[- ]?out)",
            "size_stated": r"(?:\d[\d,]*\s*(?:条|个|例|samples|examples|records|rows|images|molecules|structures|frames|tokens))",
        },
    },
    "baselines": {
        "label": "baselines and comparison",
        "pieces": {
            "baseline_named": r"(?:基线|baseline|对照|compared (?:with|to)|对比|参考方法)",
            "baseline_version": r"(?:版本|version|release|v\d|官方|official|原论文|original)",
            "comparison_conditions": r"(?:预算|budget|同等|同一(?:计算|显存|时)|same (?:compute|budget|settings|accelerator|training schedule)|comparable)",
            "metric_and_statistics": r"(?:指标|metric|均值|标准差|standard deviation|std|±|置信区间|confidence|significant|显著性)",
        },
    },
    "repro": {
        "label": "reproducibility",
        "pieces": {
            "run_command": r"(?:```|\$ |python3? |torchrun|bash |sbatch|srun|命令|command)",
            "code_version": r"(?:commit|git|哈希|hash|版本号|tag|release)",
            "data_access": r"(?:获取|下载|download|申请|access|公开|license|许可|URL|https?://)",
            "environment": r"(?:环境|environment|requirements|conda|pip|docker|镜像|image)",
        },
    },
    "limitations": {
        "label": "limitations",
        "pieces": {
            "limitation_named": r"(?:限制|局限|不足|limitation|caveat|不适用|fails?|失效|风险)",
            "concrete_condition": r"(?:当|一旦|若|如果|when\b|if\b|under .{0,20}conditions?|超过|低于|大于|小于)",
            "scope_of_use": r"(?:适用|scope|仅适用|不推荐|适用场景|范围|applies only|valid only)",
        },
    },
}

SIMULATION_SPECS = {
    "steps": ("numerical procedure / 数值求解流程", {
        "solver": r"求解|差分|有限元|积分|solver|finite (?:difference|element)|integrat",
        "convergence_or_stop": r"收敛|停止准则|终止条件|converg|stop(?:ping)? criter",
    }),
    "setup": ("simulation setup / 仿真设置", {
        "environment": r"版本|环境|version|environment",
        "discretization": r"离散|网格|步长|discreti[sz]|mesh|time step",
    }),
    "datasets": ("inputs and conditions / 输入与工况", {
        "initial_conditions": r"初始条件|初值|initial condition",
        "boundary_conditions": r"边界条件|boundary condition",
    }),
    "baselines": ("validation / 验证", {
        "reference": r"解析解|参考解|对照解|基准|加密网格|analytical|reference solution|benchmark|mesh refinement",
        "agreement": r"误差|偏差|一致性|error|deviation|agreement",
    }),
    "repro": ("reproducibility / 复现条件", {
        "run_command": r"运行命令|python3? |bash |command",
        "code_version": r"提交号|commit|哈希|hash|版本号|tag",
        "input_files": r"输入文件|配置文件|input files?|config(?:uration)? file",
        "environment": r"环境|environment|requirements|conda|pip|docker|镜像",
    }),
}
SIMULATION_NOT_APPLICABLE = {
    "setup": "ML training seeds / 训练随机种子",
    "params": "ML learning rate, batch size and epochs / 学习率、批大小和训练轮次",
    "datasets": "train/validation/test splits / 训练集、验证集与测试集划分",
    "baselines": "ML training budgets / 基线训练预算",
}

EXPERIMENTAL_SPECS = {
    "steps": ("experimental procedure / 实验流程", {
        "procedure": r"(?:称取|溶解|配制|搅拌|煅烧|干燥|合成|反应|评价|测定|表征|weigh|dissolv|prepar|stir|calcin|synthes|react|characteriz|measur)",
        "output_or_evaluation": r"(?:表征|测定|评价|检验|输出|记录|结果|characteriz|evaluat|measur|test|yield|record)",
    }),
    "setup": ("instruments and setup / 仪器与装置", {
        "instrument_or_reactor": r"(?:反应器|固定床|反应釜|马弗炉|水浴|仪器|设备|XRD|SEM|TEM|BET|FTIR|NMR|HPLC|reactor|furnace|instrument|apparatus|spectrometer)",
        "operating_conditions": r"(?:°C|℃|K\b|MPa|kPa|kV|mA|rpm|Cu\s*K|条件|温度|压力|电压|电流)",
    }),
    "params": ("experimental parameters / 实验参数", {
        "values_described": r"(?:\|\s*[^|\n]+\|\s*[-+]?\d|\d+(?:\.\d+)?\s*(?:°C|℃|MPa|kPa|mol/L|mmol/L|mg|g|mL|kV|mA|h|min|rpm|h\^-1)\b|pH\s*[=:：]?\s*\d|(?:参数|温度|压力|浓度|空速|parameter|temperature|pressure|concentration)[^\n。]{0,30}\d)",
    }),
    "datasets": ("materials and reagents / 材料与试剂", {
        "reagents_or_materials": r"(?:硝酸|硫酸|盐酸|去离子水|催化剂|前驱体|原料|试剂|溶液|材料|reagent|precursor|catalyst|solvent|solution|material|sample)",
        "purity_or_preparation": r"(?:分析纯|纯度|%|配制|mol/L|mmol/L|g\b|mL\b|mg\b|purity|analytical|grade|wt%|vol%)",
    }),
    "baselines": ("controls and comparison / 对照与评价", {
        "control_named": r"(?:对照|参比|空白|基线|商业|未改性|control|blank|reference|baseline|commercial)",
        "comparable_conditions": r"(?:相同|同等|同一|一致|same|identical|comparable)",
        "metric_and_statistics": r"(?:重复|均值|标准差|检验|显著性|p\s*[<≤]|转化率|选择性|产率|repeats?|triplicate|mean|std|±|t-test|ANOVA|conversion|selectivity|yield)",
    }),
    "repro": ("reproducibility / 可复现性", {
        "repeat_count": r"(?:\d+\s*次(?:独立)?(?:重复|实验)|重复\s*\d+\s*次|triplicate|repeats?|n\s*=\s*\d)",
        "operating_details": r"(?:温度|压力|时间|空速|升温速率|表征|temperature|pressure|duration|flow|calibration)",
    }),
}
EXPERIMENTAL_NOT_APPLICABLE = {
    "setup": "GPU/CUDA and ML training seeds / GPU、CUDA 与训练随机种子",
    "params": "ML learning rate, batch size and epochs / 学习率、批大小和训练轮次",
    "datasets": "train/validation/test splits / 训练集、验证集与测试集划分",
    "repro": "git commit and Python run command / 代码提交号与运行命令",
}
EXPERIMENTAL_REPRO_ITEMS = [
    ("repeat count", r"(?:次(?:独立)?(?:重复|实验)|重复\s*\d+\s*次|triplicate|repeats?|n\s*=\s*\d)"),
    ("instrument/setup", r"(?:反应器|固定床|反应釜|马弗炉|仪器|XRD|SEM|TEM|BET|FTIR|NMR|HPLC|reactor|furnace|instrument)"),
    ("reagent purity/conc", r"(?:分析纯|纯度|%|mol/L|mmol/L|purity|grade|wt%|vol%)"),
    ("operating conditions", r"(?:°C|℃|MPa|kPa|pH|h\^-1|rpm|temperature|pressure|duration)"),
    ("statistical test", r"(?:均值|标准差|检验|显著性|p\s*[<≤]|mean|std|±|t-test|ANOVA)"),
]

REPRO_ITEMS = [
    ("code version", r"(?:commit|git|哈希|hash|版本号|tag)"),
    ("environment", r"(?:环境|environment|requirements|conda|pip|docker|镜像)"),
    ("run command", r"(?:```|\$ |python3? |torchrun|bash |sbatch|命令|command)"),
    ("random seed", r"(?:种子|seed|random_state)"),
    ("data access", r"(?:获取|下载|download|申请|access|https?://)"),
    ("hardware", r"(?:GPU|显卡|加速卡|CPU|NVIDIA|A100|H100|V100|RTX)"),
    ("repeat count", r"(?:次重复|重复|repeats?|runs?|trials?|n\s*=\s*\d)"),
]

PLATITUDES = [
    r"future work", r"further stud", r"more research", r"有待进一步", r"未来工作", r"进一步研究",
    r"limitations exist", r"存在一定(?:的)?局限", r"受到.{0,6}限制",
]


HEADING_NUM_RE = re.compile(r"(?m)^(#{1,6}[ \t]+)(\d+(?:\.\d+)*)")
LIST_NUM_RE = re.compile(r"(?m)^([ \t]{0,8})(\d+)([.)][ \t])")
DERIVED_RE = re.compile(r"\[DERIVED(?:\b[^\]]*)?\]", re.I)
HYPHEN_ID_RE = re.compile(r"(?<=[A-Za-z]-)\d+(?:\.\d+)?[KMB]?(?![A-Za-z0-9_])")
UNIT_EXP_RE = re.compile(r"(?<=[A-Za-z°℃])\^(?:\{[-+]?\d+\}|[-+]?\d+)")
INSTRUMENT_MODEL_RE = re.compile(
    r"\b(?:ASAP|Agilent|Bruker|Shimadzu|PerkinElmer|Thermo|Waters|Zeiss|JEOL|FEI|Hitachi|Rigaku|Malvern|Mettler|Anton\s+Paar|Micromeritics)"
    r"(?:\s+[A-Za-z]+)*\s+\d{2,5}[A-Za-z]?\b"
    r"|\b[A-Z]{2,6}\s+\d{3,5}[A-Z]?\b(?!\s*(?:GB|MB|KB|TB|K|Hz|kHz|MHz|GHz|V|kV|mV|A|mA|W|kW|g|mg|kg|mL|L|s|ms|h|min|%|°C|℃|MPa|kPa|nm|um|μm|mm|cm)\b)"
)
STD_CODE_RE = re.compile(r"\bGB(?:/T)?\s*\d+(?:[.\-—]\d+)*", re.I)
AUTHOR_YEAR_RE = re.compile(
    r"\((?:[^()\n]*?(?:et al\.|等|&\s*[A-Za-z\u4e00-\u9fff]+|[A-Z][a-z]+)\s*,\s*"
    r"(?:19|20)\d{2}[a-z]?(?:\s*[;,]\s*[^()\n]*?(?:19|20)\d{2}[a-z]?)*)\)"
)


def strip_docrefs(text, structural=True):
    """Blank out numbers that label structure rather than measure anything.

    Section numbers, ordered-list markers, figure/table/section references and
    citation brackets are all digits, and none of them is a fact. Leaving them
    in would bury the handful of numbers that do need a source under noise,
    which is exactly how a numeric audit gets switched off in practice.

    `structural=False` keeps the list markers, because the coverage check needs
    them: an ordered procedure is recognised by its numbering.
    """
    out = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), text, flags=re.S)
    out = DOCREF_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = CITEBRACKET_RE.sub(lambda m: " " * len(m.group(0)), out)
    if not structural:
        return out

    def blank_group(m, gi):
        s = m.group(0)
        g = m.group(gi)
        start = m.start(gi) - m.start(0)
        return s[:start] + " " * len(g) + s[start + len(g):]

    def blank_years(m):
        return re.sub(r"\b(?:19|20)\d{2}[a-z]?\b", lambda ym: " " * len(ym.group(0)), m.group(0))

    out = HEADING_NUM_RE.sub(lambda m: blank_group(m, 2), out)
    out = LIST_NUM_RE.sub(lambda m: blank_group(m, 2), out)
    out = UNIT_EXP_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = INSTRUMENT_MODEL_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = STD_CODE_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = HYPHEN_ID_RE.sub(lambda m: " " * len(m.group(0)), out)
    out = AUTHOR_YEAR_RE.sub(blank_years, out)
    return out


def mask_versions_and_dates(text):
    """Blank out version spans and timestamps, returning the spans separately.

    A version is checked as a string against the ledger, not as a number, so it
    must not also reach the numeric audit.
    """
    spans = []

    def blank(m):
        spans.append((m.start(), m.group(0)))
        return " " * len(m.group(0))

    out = DATE_RE.sub(blank, text)
    out = VERSION_SPAN_RE.sub(blank, out)
    return out, spans


def split_blocks(text):
    """Split into audit blocks: a paragraph, or a single table row.

    Sentence-level locality is too brittle for hard-wrapped markdown: a line
    break inside a sentence would cut a citation away from the number it backs
    and report a false positive, which is the fastest way to get a numeric audit
    ignored. A block is one paragraph, except that each markdown table row is its
    own block, so a table can still be judged row by row.
    """
    blocks = []
    buf_start = None
    buf_end = None
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        is_table = stripped.startswith("|")
        if is_table or not stripped:
            if buf_start is not None:
                blocks.append((buf_start, buf_end))
                buf_start = None
            if is_table:
                blocks.append((offset, offset + len(line)))
        else:
            if buf_start is None:
                buf_start = offset
            buf_end = offset + len(line)
        offset += len(line)
    if buf_start is not None:
        blocks.append((buf_start, buf_end))
    if not blocks:
        blocks = [(0, len(text))]
    return blocks


def build_value_index(rows):
    idx = {}
    for r in rows:
        if r["confidence"] == "low":
            continue
        n = L.norm_number(r.get("value"))
        if n is None:
            continue
        for key in (round(n, 12),):
            idx.setdefault(key, []).append(r)
        if abs(n) <= 1.0:
            idx.setdefault(round(n * 100.0, 12), []).append(r)  # 0.8 <-> 80
        if n > 1.0 and n <= 100.0:
            idx.setdefault(round(n / 100.0, 12), []).append(r)
    return idx


PARAMETER_LABELS = {
    "split_seed": r"(?:(?:data(?:set)?|split)\s+(?:split\s+)?(?:random\s+)?seed|(?:random\s+)?seed\s+for\s+(?:the\s+)?(?:data\s+)?split|划分(?:随机)?种子|切分(?:随机)?种子|split_seed)",
    "seed": r"(?:(?:run|training|experiment(?:al)?)\s+(?:random\s+)?seed|(?:训练|运行|实验)(?:随机)?种子|random_seed|随机种子|seed)",
    "learning_rate": r"(?:learning[ _-]rate|lr|学习率)",
    "weight_decay": r"(?:weight[ _-]decay|权重衰减)",
    "batch_size": r"(?:batch[ _-]size|批(?:次)?大小)",
    "epochs": r"(?:epochs?|训练轮次|训练轮数)",
    "dropout": r"(?:dropout(?:[ _-]rate)?|丢弃率)",
    "grad_accum": r"(?:gradient[ _-]accumulation(?:[ _-]steps)?|grad_accum|梯度累积(?:步数)?)",
    "warmup": r"(?:warmup(?:[ _-]steps)?|预热步数)",
    "time_step": r"(?:time[ _-]step|时间步长)",
    "tolerance": r"(?:tolerance|收敛容差)",
}
PARAMETER_CLAIM = re.compile(
    r"(?<![A-Za-z0-9_])(?P<label>"
    + "|".join(f"(?P<{name}>{pattern})" for name, pattern in PARAMETER_LABELS.items())
    + r")\x60?\s*(?:(?:was\s+set\s+to|was|of|is|to|为|设为|取)\s*|[=:：]\s*)?"
    + r"(?P<value>" + L.NUM_RE.pattern + r"%?)(?![A-Za-z0-9_.])",
    re.I,
)
CLAUSE_END = re.compile(r"[。；;!?！？]|\.(?![\w/])|\n\s*\n")
PERCENT_RE = re.compile(r"(?P<bound>>=|<=|[≥≤<>])?\s*(?P<number>\d+(?:\.\d+)?)\s*%")
VECTOR_SEPARATOR = r"(?:\s*,\s*|\s+)"
VECTOR_RE = re.compile(r"\(\s*" + VECTOR_SEPARATOR.join([f"({L.NUM_RE.pattern})"] * 3) + r"\s*\)")
AXIS_VELOCITY_RE = re.compile(
    r"(?:沿\s*([xyz])\s*轴(?:方向)?的速度(?:为|是)?\s*|(?:velocity|speed)\s+(?:along|in)\s+"
    r"(?:the\s+)?([xyz])(?:[- ]axis|[- ]direction)?\s*(?:is|was|=|:)?\s*)$", re.I,
)


def percent_bound(bound):
    return {">=": "≥", "<=": "≤"}.get(bound, bound or "")


def purity_values(rows, input_dir, work):
    """Keep bounds recorded in reagent evidence or on a legacy row's source line."""
    values = {}
    source_cache = {}
    input_root = os.path.realpath(input_dir) if input_dir else None
    for row in rows:
        kind = parameter_id(row["name"])
        if kind not in ("reagent", "purity") or row["confidence"] == "low":
            continue
        raw = str(row["value"])
        if kind == "purity" and row.get("unit") == "%" and L.norm_number(raw) is not None and "%" not in raw:
            raw += "%"
        claims = {(percent_bound(match["bound"]), float(match["number"]))
                  for match in PERCENT_RE.finditer(raw)}
        rel = row.get("source_file") or ""
        locator = re.fullmatch(re.escape(rel) + r":([1-9]\d*)", row.get("source_locator") or "")
        # Older purity rows stored just the number. Reopen the exact line to
        # distinguish a certified minimum from an exact purity.
        if input_root and kind == "purity" and len(claims) == 1 and locator:
            bound, value = next(iter(claims))
            target = os.path.realpath(os.path.join(input_root, rel))
            if not bound and target.startswith(input_root + os.sep):
                if rel not in source_cache:
                    _, lines, _ = _resolve_source_lines(input_root, work, rel)
                    source_cache[rel] = lines or []
                lines = source_cache[rel]
                line = int(locator[1])
                if line <= len(lines):
                    confirmed = {(percent_bound(m["bound"]), value)
                                 for m in PERCENT_RE.finditer(lines[line - 1]) if float(m["number"]) == value}
                    if confirmed:
                        claims = confirmed if len(confirmed) == 1 else set()
        values[row["eid"]] = claims
    return values


def exempt_questions(draft):
    """Blank questions while keeping declarative sentences and character offsets."""
    question_start = re.compile(
        r"^\s*(?:is|are|was|were|which|what|how|do|does|did|can|could|has|have|when|where|will)\b",
        re.I,
    )
    chunks = re.split(r"(\n\s*\n)", draft)
    for i, block in enumerate(chunks):
        question = L.AUTHOR_QUESTION_RE.fullmatch(block)
        if not question:
            continue
        parts = [block[:question.start(3)]]
        start = question.start(3)
        for end in CLAUSE_END.finditer(block, start):
            sentence = block[start:end.end()]
            if end.group() in ("?", "？") and (
                question_start.match(sentence) or re.search(r"是否|有没有|哪[一几]?个|什么|如何|多少|[吗么][?？]$", sentence)
            ):
                sentence = re.sub(r"[^\n]", " ", sentence)
            parts.append(sentence)
            start = end.end()
        parts.append(block[start:])
        chunks[i] = "".join(parts)
    return "".join(chunks)


def composite_rows(draft, masked, token, b_start, b_end, local_rows, purities):
    """Return supporting citations for a purity claim or a cited numeric vector.

    None leaves the claim to the scalar audit. An empty list means the existing
    citations do not support this composite claim.
    """
    start, end = token.span()
    prefix = masked[max(b_start, start - 96):start]
    axis = AXIS_VELOCITY_RE.search(prefix)
    if not token[0].endswith("%") and not axis and "(" not in prefix:
        return None
    tail = draft[end:b_end]
    nearby = re.split(r"[,，;；。!?！？]|\.(?![\w/])", tail, maxsplit=1)[0]
    tagged = set(EID_RE.findall(nearby))
    cited = [r for r in local_rows if r["confidence"] != "low" and (r["eid"] in tagged)]
    if token[0].endswith("%"):
        purity = [r for r in cited if r["eid"] in purities]
        if purity:
            bound = re.search(r"(>=|<=|[≥≤<>]|\bat least|\bat most|至少|至多|不低于|不高于)\s*$", prefix, re.I)
            qualifier = bound[1].lower() if bound else ""
            qualifier = {"at least": "≥", "至少": "≥", "不低于": "≥",
                         "at most": "≤", "至多": "≤", "不高于": "≤"}.get(qualifier, qualifier)
            claim = percent_bound(qualifier), L.norm_number(token[0])
            return [r for r in purity if claim in purities[r["eid"]]]

    if axis and re.match(r"\s*(?:m/s|m\s+s[−-]1)\b", masked[end:b_end]):
        component = "xyz".index((axis[1] or axis[2]).lower())
        vectors = [(r, VECTOR_RE.search(str(r["value"]))) for r in cited if r["kind"] == "config_value"]
        if any(vector for _, vector in vectors):
            return [r for r, vector in vectors if vector and
                    L.same_number(L.norm_number(vector[component + 1]), L.norm_number(token[0]))]

    if "(" in masked[max(b_start, start - 80):start]:
        for vector in VECTOR_RE.finditer(masked, max(b_start, start - 80), min(b_end, end + 80)):
            if not vector.start() <= start < vector.end():
                continue
            tags = set(EID_RE.findall(re.split(r"[,，;；。!?！？]|\.(?![\w/])",
                                               draft[vector.end():b_end], maxsplit=1)[0]))
            sources = [(r, VECTOR_RE.search(str(r["value"]))) for r in local_rows
                       if r["eid"] in tags and r["confidence"] != "low"]
            if any(value for _, value in sources):
                claim = tuple(map(L.norm_number, vector.groups()))
                return [r for r, value in sources if value and tuple(map(L.norm_number, value.groups())) == claim]
    return None


def parameter_id(label):
    identity = L.parameter_identity(label)
    if identity == "split_seed":
        return identity
    leaf = label.rsplit(".", 1)[-1]
    for name, pattern in PARAMETER_LABELS.items():
        if re.fullmatch(pattern, leaf, re.I):
            return name
    return identity


def _number_matches_row(row_value, token_num, raw_token):
    rv = L.norm_number(row_value)
    if rv is None or token_num is None:
        return False
    if L.same_number(rv, token_num):
        return True
    if raw_token.endswith("%") and abs(rv) <= 1.0 and L.same_number(rv * 100.0, token_num):
        return True
    if not raw_token.endswith("%") and abs(token_num) <= 1.0 and isinstance(row_value, str) and "%" in row_value and L.same_number(rv / 100.0, token_num):
        return True
    return False


def supports_parameter(row, name, value, raw_value=""):
    return (row["confidence"] != "low" and parameter_id(row["name"]) == name
            and _number_matches_row(row["value"], value, raw_value))


def audit_parameter_claims(draft, rows):
    """Bind each recognised scalar claim to citations immediately after it."""
    eligible = re.sub(r"<!--.*?-->|" + FENCE_RE.pattern + r"|(?m:^[ \t]*\|[^\n]*)",
                      lambda m: " " * len(m.group()), draft, flags=re.S)
    matches = list(PARAMETER_CLAIM.finditer(eligible))
    findings = []
    has_split_seed = any(parameter_id(r["name"]) == "split_seed" for r in rows)
    for i, match in enumerate(matches):
        label = match["label"]
        name = parameter_id(label)
        if name == "seed" and has_split_seed:
            before_label = eligible[max(0, match.start() - 30):match.start()]
            if re.search(r"split|dataset|划分|切分", before_label, re.I):
                name = "split_seed"
        raw_val = match["value"]
        value = L.norm_number(raw_val)
        end = matches[i + 1].start() if i + 1 < len(matches) else len(draft)
        boundary = CLAUSE_END.search(eligible, match.end(), end)
        end = boundary.start() if boundary else end
        local = set(EID_RE.findall(eligible[match.end():end]))
        candidates = [r for r in rows if supports_parameter(r, name, value, raw_val)]
        if local.intersection(r["eid"] for r in candidates):
            continue
        # Familiar labels can have study-specific meanings. Require a ledger
        # identity for this parameter before treating the inference as blocking.
        if not any(parameter_id(r["name"]) == name for r in rows):
            continue
        line = draft.count("\n", 0, match.start()) + 1
        findings.append({
            "kind": "parameter_citation_mismatch",
            "text": raw_val, "value": value, "line": line,
            "parameter": name, "cited_eids": sorted(local),
            "context": L.snippet(draft[match.start():end], 160),
            "candidate_eids": [r["eid"] for r in candidates][:4],
            "fix": "line %d: cite evidence for %s at this value, or correct the claim" % (line, name),
        })
    return findings


def lookup(idx, n):
    if n is None:
        return []
    for key in (round(n, 12), round(n * 100.0, 12), round(n / 100.0, 12)):
        rows = idx.get(key)
        if rows:
            return rows
    return []


UNIT_CELLS = {"1", "-", "n/a", "na", "none", "dimensionless", "%", "percent"}


def _unit_cell(masked, pos):
    """Classify a numeric token that sits alone in a table cell.

    Returns (is_unit_token, row_has_other_number).

    A parameter table has a unit column, and for a dimensionless parameter that
    column holds "1". Auditing that "1" as a measured value produces one false
    positive per row, so a lone "1" is read as a unit label when the row already
    carries another number, or when the row's citation records a non-numeric
    value such as a precision name. A "1" that is the row's only number and whose
    citation is numeric is still audited.
    """
    line_start = masked.rfind("\n", 0, pos) + 1
    line_end = masked.find("\n", pos)
    if line_end < 0:
        line_end = len(masked)
    line = masked[line_start:line_end]
    if not line.strip().startswith("|"):
        return False, False
    cell_start = masked.rfind("|", 0, pos) + 1
    cell_end = masked.find("|", pos)
    if cell_end < 0:
        return False, False
    cell = masked[cell_start:cell_end].strip()
    others = [c.strip() for c in line.strip().strip("|").split("|")]
    numeric_others = [c for c in others if c != cell and L.norm_number(c) is not None]
    return cell in UNIT_CELLS, bool(numeric_others)


def audit_numbers(draft, rows, purities=None):
    masked = strip_docrefs(draft)
    numeric_text, _vspans = mask_versions_and_dates(masked)
    idx = build_value_index(rows)
    if purities is None:
        purities = purity_values(rows, None, "")
    by_eid = {r["eid"]: r for r in rows}
    code_spans = [(m.start(), m.end()) for m in FENCE_RE.finditer(draft)]
    blocks = split_blocks(masked)
    block_eids = [sorted(set(EID_RE.findall(draft[a:b]))) for a, b in blocks]

    def block_of(pos):
        for i, (a, b) in enumerate(blocks):
            if a <= pos < b:
                return i
        return len(blocks) - 1

    def in_code(pos):
        return any(a <= pos < b for a, b in code_spans)

    def clause_of(pos, b_start, b_end):
        c_start = b_start
        for cm in CLAUSE_END.finditer(draft, b_start, pos):
            c_start = cm.end()
        cm_end = CLAUSE_END.search(draft, pos, b_end)
        c_end = cm_end.end() if cm_end else b_end
        return draft[c_start:c_end]

    findings = []
    for m in TOKEN_RE.finditer(numeric_text):
        raw = m.group(0)
        n = L.norm_number(raw)
        if n is None:
            continue
        pos = m.start()
        bi = block_of(pos)
        b_start, b_end = blocks[bi] if 0 <= bi < len(blocks) else (0, len(draft))
        local = block_eids[bi] if 0 <= bi < len(block_eids) else []
        local_rows = [by_eid[e] for e in local if e in by_eid]
        ctx = masked[max(0, pos - 90):pos + 90].replace("\n", " ")
        before = numeric_text[max(0, pos - 30):pos]
        after = numeric_text[m.end():m.end() + 30]
        is_code = in_code(pos)

        exact = composite_rows(draft, masked, m, b_start, b_end, local_rows, purities)
        if exact == []:
            findings.append({"kind": "composite_citation_mismatch", "text": raw, "value": n,
                             "context": L.snippet(ctx, 160), "candidate_eids": [],
                             "in_code_block": is_code,
                             "fix": "check the cited purity bound or the ordered vector components"})
            continue
        if exact is None:
            exact = [r for r in local_rows if r["confidence"] != "low"
                     and _number_matches_row(r["value"], n, raw)]
        if exact:
            continue
        is_unit, row_has_other = _unit_cell(masked, pos)
        if is_unit and (row_has_other or (local_rows and all(
                L.norm_number(r["value"]) is None for r in local_rows))):
            continue
        if DERIVED_RE.search(clause_of(pos, b_start, b_end)):
            findings.append({
                "kind": "derived_number",
                "text": raw, "value": n, "context": L.snippet(ctx, 160),
                "candidate_eids": [], "in_code_block": is_code,
                "fix": "marked [DERIVED]; ensure the operand values and formula are cited",
            })
            continue
        anywhere = lookup(idx, n)
        if anywhere:
            findings.append({
                "kind": "value_without_local_citation",
                "text": raw, "value": n,
                "context": L.snippet(ctx, 160),
                "candidate_eids": [r["eid"] for r in anywhere][:4],
                "in_code_block": is_code,
                "fix": "cite the eid next to this number, or confirm it is a derived value and mark it [DERIVED]",
            })
            continue
        if re.fullmatch(r"[-+]?\d{1,2}", raw) and not is_code and _is_ordinal_context(before, after, raw):
            findings.append({
                "kind": "ordinal_or_label",
                "text": raw, "value": n, "context": L.snippet(ctx, 160),
                "candidate_eids": [], "in_code_block": is_code,
                "fix": "looks like a step/enumeration label; reword if it could be read as a measurement",
            })
            continue
        findings.append({
            "kind": "unsourced_number",
            "text": raw, "value": n, "context": L.snippet(ctx, 160),
            "candidate_eids": [], "in_code_block": is_code,
            "fix": "remove the number, add the source file/line to the ledger, or mark it TO-CONFIRM",
        })
    return findings, [e for sub in block_eids for e in sub]


def _is_ordinal_context(before, after, raw):
    return bool(re.search(r"(?:第|No\.?\s*|#)\s*$", before, re.I)) or bool(
        re.match(r"^\s*(?:个?(?:阶段|步骤?|类|种|组|项|部分)|(?:st|nd|rd|th)\b|stage|phase|step|group|class|case|part)\b", after, re.I))


def audit_versions(draft, rows):
    """Check version strings as strings: '2.1.2' must appear in a cited row's value."""
    masked = strip_docrefs(draft)
    _numeric, spans = mask_versions_and_dates(masked)
    blocks = split_blocks(masked)
    def block_eids_at(pos):
        for a, b in blocks:
            if a <= pos < b:
                return sorted(set(EID_RE.findall(draft[a:b])))
        return []

    ledger_strings = [(r["eid"], str(r.get("display") or r.get("value") or "")) for r in rows
                      if r["confidence"] != "low"]
    code_spans = [(m.start(), m.end()) for m in FENCE_RE.finditer(draft)]
    findings = []
    for pos, raw in spans:
        if re.match(r"^\d{4}[-/.]", raw) or re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", raw):
            continue  # timestamp: not a version
        bare = raw.lstrip("vV")
        pattern = re.compile(r"(?<![\w.])v?" + re.escape(bare) + r"(?!\d|\.\d)", re.I)
        local = set(block_eids_at(pos))
        elsewhere = [eid for eid, s in ledger_strings if pattern.search(s)]
        if local.intersection(elsewhere):
            continue
        findings.append({
            "kind": "version_without_local_citation" if elsewhere else "unsourced_version",
            "text": raw,
            "value": None,
            "context": L.snippet(masked[max(0, pos - 80):pos + 80], 150),
            "candidate_eids": elsewhere[:4],
            "in_code_block": any(a <= pos < b for a, b in code_spans),
            "fix": "cite the eid that records this version, or drop the version from the prose",
        })
    return findings


def audit_table(draft, rows):
    """Check markdown-table rows against the ledger.

    A row that cites eids is checked against exactly those rows: at least one
    cited value has to be corroborated by the row's own cells. That is stronger
    than matching on the parameter name, because a table row and the sentence it
    summarises must agree on the value, not merely on the label. Rows with no
    citation fall back to name matching and are reported as unbacked.
    """
    by_name = {}
    for r in rows:
        canon, _ = L.canonical_param(r["name"])
        if canon:
            by_name.setdefault(canon, []).append(r)
    by_eid = {r["eid"]: r for r in rows}
    problems = []
    checked = 0
    parameter_column = value_column = None
    for line_no, line in enumerate(draft.splitlines(), start=1):
        s = line.strip()
        if not s.startswith("|"):
            parameter_column = value_column = None
            continue
        if set(s) <= set("|-: "):
            continue
        cells = [c.strip().strip("`*") for c in s.strip("|").split("|")]
        if len(cells) < 2:
            continue
        headers = [c.lower() for c in cells]
        if set(headers) & {"parameter", "参数"} and set(headers) & {"value", "值", "取值"}:
            parameter_column = next(i for i, h in enumerate(headers) if h in {"parameter", "参数"})
            value_column = next(i for i, h in enumerate(headers) if h in {"value", "值", "取值"})
            continue
        cited = [by_eid[e] for e in EID_RE.findall(s) if e in by_eid]
        if parameter_column is not None and max(parameter_column, value_column) < len(cells):
            label = cells[parameter_column]
            name = parameter_id(label)
            raw = EID_RE.sub("", cells[value_column]).strip(" \x60")
            value = L.norm_number(raw)
            if value is not None and any(parameter_id(r["name"]) == name for r in rows):
                checked += 1
                candidates = [r for r in rows if supports_parameter(r, name, value, raw)]
                if not any(supports_parameter(r, name, value, raw) for r in cited):
                    problems.append({
                        "line": line_no, "parameter": label, "table_values": [raw],
                        "ledger": {r["eid"]: r["display"] for r in cited},
                        "fix": "cite the row for this parameter and value (candidates: %s)" % (
                            ", ".join(r["eid"] for r in candidates[:4]) or "none"),
                    })
                continue
        numeric = [(c, L.norm_number(c)) for c in cells]
        numeric = [(c, n) for c, n in numeric if n is not None]
        if cited:
            checked += 1
            ok = False
            for r in cited:
                v = L.norm_number(r.get("value"))
                if v is not None:
                    if any(_number_matches_row(r.get("value"), n, c_raw) for c_raw, n in numeric):
                        ok = True
                        break
                else:
                    needle = str(r.get("display") or "").strip()
                    if needle and needle.lower() in s.lower():
                        ok = True
                        break
            if not ok:
                problems.append({
                    "line": line_no,
                    "parameter": cited[0]["name"],
                    "table_values": [c for c in cells if L.norm_number(c) is not None],
                    "ledger": {r["eid"]: L.norm_number(r.get("value")) for r in cited},
                    "fix": ("the row cites %s but no cell repeats that value: fix the table or the "
                            "citation, and say which source won" % ", ".join(r["eid"] for r in cited)),
                })
            continue
        name_led = None
        for c in cells[:1]:
            canon, _ = L.canonical_param(c)
            if canon and canon in by_name:
                name_led = canon
                break
        if not name_led or not numeric:
            continue
        checked += 1
        ledger_vals = {r["eid"]: L.norm_number(r["value"]) for r in by_name[name_led]}
        if any(any(lv is not None and _number_matches_row(lv, v, c_raw) for lv in ledger_vals.values())
               for c_raw, v in numeric):
            continue
        problems.append({
            "line": line_no,
            "parameter": name_led,
            "table_values": [c for c in cells if L.norm_number(c) is not None],
            "ledger": ledger_vals,
            "fix": ("the row has no [E####] citation and its value matches no ledger row for "
                    "'%s': add the citation or correct the value" % name_led),
        })
    return problems, checked


def coverage_body(draft):
    draft = re.sub(r"<!--.*?-->", "", draft, flags=re.S)
    return "\n\n".join(block for block in re.split(r"\n\s*\n", draft)
                       if not re.match(r"\s*(?:[-*]\s+)?\**TO-CONFIRM\b", block, re.I))


def audit_coverage(draft, simulation=False, experimental=False):
    body = strip_docrefs(coverage_body(draft), structural=False)
    open_questions = Counter(q["element"] for q in L.draft_questions(draft))
    out = {}
    for key, spec in ELEMENT_SPECS.items():
        if simulation:
            label, pieces = SIMULATION_SPECS.get(key, (spec["label"], spec["pieces"]))
        elif experimental:
            label, pieces = EXPERIMENTAL_SPECS.get(key, (spec["label"], spec["pieces"]))
        else:
            label, pieces = spec["label"], spec["pieces"]
        matched, missing = [], []
        for piece, pattern in pieces.items():
            if re.search(pattern, body, re.I | re.M):
                matched.append(piece)
            else:
                missing.append(piece)
        if not missing:
            status = "complete"
        elif matched:
            status = "partial"
        else:
            status = "missing"
        out[key] = {
            "label": label,
            "status": status,
            "matched": matched,
            "missing": missing,
            "open_questions": open_questions[key],
        }
        if simulation and key in SIMULATION_NOT_APPLICABLE:
            out[key]["not_applicable"] = SIMULATION_NOT_APPLICABLE[key]
        elif experimental and key in EXPERIMENTAL_NOT_APPLICABLE:
            out[key]["not_applicable"] = EXPERIMENTAL_NOT_APPLICABLE[key]
    return out


def audit_repro(draft, simulation=False, experimental=False):
    body = strip_docrefs(coverage_body(draft))
    if experimental:
        items = list(EXPERIMENTAL_REPRO_ITEMS)
    else:
        items = list(REPRO_ITEMS)
        if simulation:
            items = [(name, pat) for name, pat in items if name != "data access"]
            items.append(("input files", SIMULATION_SPECS["repro"][1]["input_files"]))
            if re.search(r"\bdeterministic\b|确定性", body, re.I):
                items = [(name, pat) for name, pat in items if name not in {"random seed", "repeat count"}]
    return [{"item": name, "present": bool(re.search(pat, body, re.I))} for name, pat in items]


def _limitations_scope(body):
    """Extract paragraphs under a Limitations heading or containing limitation keywords."""
    sections = []
    in_lim = False
    lim_level = 99
    for block in re.split(r"\n\s*\n", body):
        s = block.strip()
        if not s:
            continue
        hm = re.match(r"^(#{1,6})\s+(.+)$", s.splitlines()[0])
        if hm:
            lvl = len(hm.group(1))
            htitle = hm.group(2)
            if re.search(r"limitation|caveat|scope|局限|限制|不足|适用范围", htitle, re.I):
                in_lim = True
                lim_level = lvl
                sections.append(s)
                continue
            elif in_lim and lvl <= lim_level:
                in_lim = False
        if in_lim or re.search(ELEMENT_SPECS["limitations"]["pieces"]["limitation_named"], s, re.I):
            sections.append(s)
    return "\n\n".join(sections)


def audit_limitations(draft, simulation=False, experimental=False):
    body = strip_docrefs(coverage_body(draft))
    scoped = _limitations_scope(body)
    plat = [p for p in PLATITUDES if re.search(p, scoped, re.I)]
    has_cond = bool(re.search(r"(?:当|一旦|若|如果|when\b|if\b|超过|低于|大于|小于)", scoped, re.I))
    lim = audit_coverage(draft, simulation, experimental)["limitations"]
    return {
        "status": lim["status"],
        "has_failure_condition": has_cond,
        "platitudes_found": plat,
        "ok": lim["status"] != "missing" and has_cond and not plat,
        "fix": ("state when the method fails (input size, distribution shift, missing metadata) "
                "and delete boilerplate about future work"),
    }


def audit_citations(draft, rows):
    cited = set(EID_RE.findall(draft))
    for m in DERIVED_RE.finditer(draft):
        cited.update(re.findall(r"\b(E\d{4})\b", m.group(0)))
    high_value = [r for r in rows if L.canonical_param(r["name"])[0] and r["confidence"] == "high"]
    uncited = [r for r in high_value if r["eid"] not in cited]
    unknown = sorted(e for e in cited if not any(r["eid"] == e for r in rows))
    return {
        "cited_eids": len(cited),
        "unknown_eids": unknown,
        "uncited_high_value": [
            {"eid": r["eid"], "name": r["name"], "value": r["display"], "source": r["source_locator"]}
            for r in uncited[:40]
        ],
        "uncited_high_value_count": len(uncited),
    }


def render_md(report):
    zh = report.get("language") == "zh"
    T = (lambda a, b: a + " / " + b) if zh else (lambda a, b: b)
    o = ["# Draft audit\n"]
    o.append("%s: `%s`" % (T("草稿", "Draft"), report["draft"]))
    o.append("")
    nums = report["numbers"]
    counts = {}
    for f in nums:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    o.append("## " + T("数字溯源", "Number provenance"))
    o.append("")
    o.append("%s: %d   " % (T("发现条目", "Findings"), len(nums)) + "  ".join(
        "- %s: %d" % (k, v) for k, v in sorted(counts.items())))
    o.append("")
    if nums:
        o.append("| " + T("类型", "kind") + " | " + T("值", "value") + " | " + T("上下文", "context") + " | " + T("建议", "fix") + " |")
        o.append("|---|---|---|---|")
        for f in nums[:60]:
            o.append("| %s | `%s`%s | %s | %s |" % (
                f["kind"], f["text"], " (code)" if f.get("in_code_block") else "",
                f["context"].replace("|", "\\|"), f["fix"]))
    else:
        o.append(T("数字与参数引证检查未发现问题。", "No issues found in the number and parameter citation checks."))
    o.append("")
    o.append("## " + T("PDF页级证据与统计口径", "PDF anchors and claim scope"))
    o.append("")
    for item in report.get("provenance", []):
        o.append("- %s `%s`: %s" % (item["eid"], item.get("locator", ""), item["message"]))
    for kind in ("issues", "review"):
        for item in report.get("claim_scope", {}).get(kind, []):
            o.append("- %s %s [%s]: %s" % (kind, item["eid"], item.get("kind", "scope_review"), item["message"]))
            if item.get("claim"):
                o.append("  - %s: %s" % (item["source_locator"], item["claim"]))
    o.append(T("口径注释由读文者核对原文后提供；自动检查不能代替语义审阅。", "Scope annotations require source review; automated checks do not establish semantic correctness."))
    o.append("")
    o.append("## " + T("参数表对齐", "Parameter table alignment"))
    o.append("")
    t = report["table"]
    o.append("%s: %d, %s: %d" % (T("已核对行", "rows checked"), t["checked"],
                                 T("不一致", "mismatched"), len(t["problems"])))
    for p in t["problems"]:
        o.append("- line %d `%s`: table says %s, ledger says %s — %s" % (
            p["line"], p["parameter"], ", ".join(p["table_values"]), p["ledger"], p["fix"]))
    o.append("")
    o.append("## " + T("六要素覆盖", "Six-element coverage"))
    o.append("")
    o.append("| " + T("要素", "element") + " | " + T("状态", "status") + " | " + T("缺口", "missing pieces") + " |")
    o.append("|---|---|---|")
    for k, v in report["coverage"].items():
        details = ", ".join(v["missing"])
        if v.get("open_questions"):
            details = " · ".join(filter(None, [details, T("待确认", "Open questions") + " %d" % v["open_questions"]]))
        if v.get("not_applicable"):
            details = " · ".join(filter(None, [details, T("不适用", "N/A") + " — " + v["not_applicable"]]))
        o.append("| %s | %s | %s |" % (v["label"], v["status"], details or "-"))
    o.append("")
    o.append("## " + T("可复现清单", "Reproducibility checklist"))
    o.append("")
    for item in report["repro"]:
        o.append("- [%s] %s" % ("x" if item["present"] else " ", item["item"]))
    o.append("")
    o.append("## " + T("限制条件", "Limitations"))
    o.append("")
    lim = report["limitations"]
    o.append("%s: %s; %s: %s; %s: %s" % (
        T("状态", "status"), lim["status"],
        T("有具体失效条件", "has a failure condition"), lim["has_failure_condition"],
        T("套话", "platitudes"), lim["platitudes_found"] or "-"))
    o.append("")
    o.append("## " + T("引用覆盖", "Citation coverage"))
    o.append("")
    o.append("%s: %d; %s: %d" % (T("被引用 eid", "cited eids"), report["citations"]["cited_eids"],
                                 T("未引用的高置信参数", "uncited high-confidence parameters"),
                                 report["citations"]["uncited_high_value_count"]))
    if report["citations"]["unknown_eids"]:
        o.append("")
        o.append("**" + T("台账中不存在的 eid", "eids that do not exist in the ledger") + "**: " +
                 ", ".join(report["citations"]["unknown_eids"]))
    o.append("")
    must = report["must_fix"]
    o.append("## " + T("必须修复", "Must fix"))
    o.append("")
    if must:
        for item in must:
            o.append("1. " + item)
    else:
        o.append(T("无。", "None."))
    o.append("")
    o.append("## " + T("结论", "Verdict"))
    o.append("")
    o.append("`%s`" % report["verdict"])
    o.append("")
    return "\n".join(o)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit a methods/experiments draft against its evidence ledger.")
    ap.add_argument("--draft", required=True)
    ap.add_argument("--input", help="source directory (defaults to the scan inventory)")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--strict", action="store_true", help="exit 1 on a blocking audit issue")
    ap.add_argument("--language", default=None, choices=["zh", "en"])
    ap.add_argument("--companion", action="append", default=[],
                    help="also audit a separately authored table, appendix, or summary")
    args = ap.parse_args(argv)

    if not os.path.isfile(args.draft):
        print(json.dumps({"status": "failed", "error": "draft not found: %s" % args.draft}), file=sys.stderr)
        return 2
    draft = L.read_text(args.draft)
    if draft is None:
        print(json.dumps({"status": "failed", "error": "draft is not readable text: %s" % args.draft}), file=sys.stderr)
        return 2

    draft = expand_citation_lists(draft)
    ledger_path = os.path.join(args.work, "evidence.json")
    ledger = L.load_json(ledger_path) or {}
    rows = ledger.get("rows", [])
    contract = L.load_json(os.path.join(args.work, "contract.json")) or {}
    lang = args.language or contract.get("deliverable_language") or (
        "zh" if len(re.findall(r"[\u4e00-\u9fff]", draft)) > 40 else "en")

    claims = exempt_questions(draft)
    inventory = L.load_json(os.path.join(args.work, "inventory.json")) or {}
    purities = purity_values(rows, args.input or inventory.get("input"), args.work)
    findings, _ = audit_numbers(claims, rows, purities)
    findings += audit_versions(claims, rows)
    findings += audit_parameter_claims(claims, rows)
    table_problems, table_checked = audit_table(claims, rows)
    simulation = L.is_simulation(contract)
    experimental = L.is_experimental(contract)
    coverage = audit_coverage(draft, simulation, experimental)
    repro = audit_repro(draft, simulation, experimental)
    limitations = audit_limitations(draft, simulation, experimental)
    cited_set = set(EID_RE.findall(draft))
    for m in DERIVED_RE.finditer(draft):
        cited_set.update(re.findall(r"\b(E\d{4})\b", m.group(0)))
    from pdf_sources import audit_pdf, source_hashes
    from claim_scope import audit_comparisons, required_evidence
    source_dir = args.input or inventory.get("input")
    scope_issues, scope_review = audit_comparisons(claims, rows, source_dir, args.work)
    from parameter_schedule import audit_schedules
    documents = [(os.path.basename(args.draft), draft)]
    schedules = [(os.path.basename(args.draft), claims)]
    companion_hashes = {}
    for path in args.companion:
        companion = L.read_text(path)
        if companion is None:
            print(json.dumps({"status": "failed", "error": "companion is not readable text: " + path}), file=sys.stderr)
            return 2
        documents.append((os.path.basename(path), expand_citation_lists(companion)))
        schedules.append(documents[-1])
        companion_hashes[os.path.abspath(path)] = L.sha256_file(path)
    scope_review += audit_schedules(schedules, rows, ledger.get("parameter_schedules") or [])
    citations = audit_citations("\n\n".join(text for _, text in documents), rows)
    document_ids = set(cited_set)
    for _, text in documents[1:]:
        document_ids.update(EID_RE.findall(text))
        for match in DERIVED_RE.finditer(text):
            document_ids.update(re.findall(r"\bE\d{4}\b", match.group(0)))
    source_ids = required_evidence(rows, document_ids)
    provenance_issues = audit_pdf(rows, source_ids, source_dir, args.work)
    cited_files = {row["source_file"] for row in rows if row["eid"] in source_ids}
    scanned_hashes = {item["relpath"]: item["sha256"] for item in inventory.get("files", [])
                      if item["relpath"] in cited_files and item.get("sha256")
                      and not item["relpath"].lower().endswith(".pdf")}
    from attribution import audit_attributions
    attribution_issues = audit_attributions(documents, rows, source_dir, inventory.get("files", []), args.work)
    if os.path.isfile(ledger_path) and rows:
        for r in rows:
            r["cited_in_draft"] = r["eid"] in cited_set
        ledger["rows"] = rows
        L.write_json(ledger_path, ledger)

    must_fix = []
    unsourced = [f for f in findings
                 if f["kind"] in ("unsourced_number", "unsourced_version") and not f.get("in_code_block")]
    if unsourced:
        must_fix.append("replace or source %d number/version(s) that appear nowhere in the ledger: %s" % (
            len(unsourced), ", ".join(sorted({f["text"] for f in unsourced})[:12])))
    misbound = [f for f in findings if f["kind"] in (
        "parameter_citation_mismatch", "composite_citation_mismatch") and not f.get("in_code_block")]
    must_fix.extend(dict.fromkeys(f["fix"] for f in misbound))
    local_gaps = [f for f in findings if f["kind"] in (
        "value_without_local_citation", "version_without_local_citation") and not f.get("in_code_block")]
    if local_gaps:
        must_fix.append("attach the supporting citation to %d nearby number/version claim(s)" % len(local_gaps))
    if table_problems:
        must_fix.append("reconcile %d table row(s) that disagree with the ledger" % len(table_problems))
    if citations["unknown_eids"]:
        must_fix.append("remove eids that are not in the ledger: " + ", ".join(citations["unknown_eids"][:8]))
    must_fix.extend("repair source %s: %s" % (i["eid"], i["message"]) for i in provenance_issues)
    must_fix.extend("repair comparison %s: %s" % (i["eid"], i["message"]) for i in scope_issues)
    must_fix.extend(item["message"] for item in attribution_issues)
    blocking_issues = list(must_fix)
    must_fix.extend("review scope %s: %s" % (i["eid"], i["message"]) for i in scope_review)
    for key, val in coverage.items():
        if val["status"] != "complete":
            must_fix.append("complete the %s element (missing: %s)" % (val["label"], ", ".join(val["missing"])))
    missing_repro = [i["item"] for i in repro if not i["present"]]
    if missing_repro:
        must_fix.append("state reproducibility items: " + ", ".join(missing_repro))
    if not limitations["ok"]:
        must_fix.append(limitations["fix"])
    blocking = bool(blocking_issues)
    verdict = "blocked" if blocking else ("needs_revision" if must_fix else "ready")
    report = {
        "schema": "mew-draft-audit/v1",
        "draft": os.path.abspath(args.draft),
        "draft_sha256": L.sha256_file(args.draft),
        "evidence_sha256": L.sha256_file(ledger_path) if os.path.isfile(ledger_path) else None,
        "pdf_source_sha256": source_hashes(rows, source_ids, source_dir),
        "scanned_source_sha256": scanned_hashes,
        "document_eids": sorted(source_ids),
        "companion_sha256": companion_hashes,
        "language": lang,
        "verdict": verdict,
        "numbers": findings,
        "table": {"checked": table_checked, "problems": table_problems},
        "coverage": coverage,
        "repro": repro,
        "limitations": limitations,
        "citations": citations,
        "must_fix": must_fix,
        "blocking_issues": blocking_issues,
        "provenance": provenance_issues,
        "claim_scope": {"issues": scope_issues, "review": scope_review},
        "attribution_issues": attribution_issues,
        "counts": {
            "unsourced_numbers": len(unsourced),
            "parameter_citation_mismatches": len(misbound),
            "value_without_local_citation": sum(
                1 for f in findings if f["kind"] in ("value_without_local_citation",
                                                     "version_without_local_citation")),
            "table_mismatches": len(table_problems),
            "pdf_provenance_issues": len(provenance_issues),
            "claim_scope_issues": len(scope_issues),
            "claim_scope_reviews": len(scope_review),
            "attribution_issues": len(attribution_issues),
            "elements_complete": sum(1 for v in coverage.values() if v["status"] == "complete"),
            "elements_total": len(coverage),
        },
    }
    L.ensure_dir(args.work)
    L.write_json(os.path.join(args.work, "audit.json"), report)
    L.write_text(os.path.join(args.work, "audit.md"), render_md(report))
    print(json.dumps({
        "status": "ok", "verdict": verdict, "counts": report["counts"],
        "must_fix": must_fix, "artifacts": [
            os.path.join(args.work, "audit.json"), os.path.join(args.work, "audit.md")],
    }, ensure_ascii=False, indent=2))
    if args.strict and blocking:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
