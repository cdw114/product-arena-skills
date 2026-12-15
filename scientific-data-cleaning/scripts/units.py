"""Exact Decimal scientific unit canonicalization, conversion, and reversibility checking.

Uses Python decimal.Decimal to prevent binary float precision drift.
Supports linear conversions, affine temperature conversions, explicit custom factors,
and molecular-weight-mediated molar <-> mass concentration conversions ONLY when MW is provided.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Dict, List, Optional, Tuple

from encoding_io import repair_mojibake_text

# Linear unit registry: dimension -> {canonical_unit: factor_to_dimension_base}
# All factors are exact Decimal values relative to each dimension's canonical SI/base unit.
LINEAR_UNITS: Dict[str, Dict[str, Decimal]] = {
    "mass": {
        "pg": Decimal("1e-12"),
        "ng": Decimal("1e-9"),
        "μg": Decimal("1e-6"),
        "mg": Decimal("1e-3"),
        "g": Decimal("1"),
        "kg": Decimal("1e3"),
        "t": Decimal("1e6"),
    },
    "volume": {
        "pL": Decimal("1e-12"),
        "nL": Decimal("1e-9"),
        "μL": Decimal("1e-6"),
        "mL": Decimal("1e-3"),
        "cL": Decimal("1e-2"),
        "dL": Decimal("1e-1"),
        "L": Decimal("1"),
        "m^3": Decimal("1e3"),
        "cm^3": Decimal("1e-3"),
        "mm^3": Decimal("1e-6"),
    },
    "length": {
        "pm": Decimal("1e-12"),
        "Å": Decimal("1e-10"),
        "nm": Decimal("1e-9"),
        "μm": Decimal("1e-6"),
        "mm": Decimal("1e-3"),
        "cm": Decimal("1e-2"),
        "dm": Decimal("1e-1"),
        "m": Decimal("1"),
        "km": Decimal("1e3"),
    },
    "area": {
        "mm^2": Decimal("1e-6"),
        "cm^2": Decimal("1e-4"),
        "m^2": Decimal("1"),
        "ha": Decimal("1e4"),
        "km^2": Decimal("1e6"),
    },
    "time": {
        "ns": Decimal("1e-9"),
        "μs": Decimal("1e-6"),
        "ms": Decimal("1e-3"),
        "s": Decimal("1"),
        "min": Decimal("60"),
        "h": Decimal("3600"),
        "d": Decimal("86400"),
        "wk": Decimal("604800"),
    },
    "pressure": {
        "Pa": Decimal("1"),
        "hPa": Decimal("1e2"),
        "kPa": Decimal("1e3"),
        "MPa": Decimal("1e6"),
        "GPa": Decimal("1e9"),
        "mbar": Decimal("1e2"),
        "bar": Decimal("1e5"),
        "atm": Decimal("101325"),
        "Torr": Decimal("101325") / Decimal("760"),
        "mmHg": Decimal("133.322387415"),
        "psi": Decimal("6894.757293168"),
    },
    "energy": {
        "mJ": Decimal("1e-3"),
        "J": Decimal("1"),
        "kJ": Decimal("1e3"),
        "MJ": Decimal("1e6"),
        "cal": Decimal("4.184"),
        "kcal": Decimal("4184"),
        "Wh": Decimal("3600"),
        "kWh": Decimal("3600000"),
        "eV": Decimal("1.602176634e-19"),
        "keV": Decimal("1.602176634e-16"),
        "MeV": Decimal("1.602176634e-13"),
    },
    "power": {
        "μW": Decimal("1e-6"),
        "mW": Decimal("1e-3"),
        "W": Decimal("1"),
        "kW": Decimal("1e3"),
        "MW": Decimal("1e6"),
    },
    "frequency": {
        "Hz": Decimal("1"),
        "kHz": Decimal("1e3"),
        "MHz": Decimal("1e6"),
        "GHz": Decimal("1e9"),
    },
    # Mass concentration base unit: g/L
    # Note: 1 mg/L == 1 μg/mL == 1e-3 g/L; 1 μg/L == 1 ng/mL == 1e-6 g/L.
    "mass_concentration": {
        "fg/mL": Decimal("1e-12"),
        "pg/L": Decimal("1e-12"),
        "pg/mL": Decimal("1e-9"),
        "ng/L": Decimal("1e-9"),
        "ng/dL": Decimal("1e-8"),
        "ng/mL": Decimal("1e-6"),
        "μg/L": Decimal("1e-6"),
        "μg/dL": Decimal("1e-5"),
        "μg/mL": Decimal("1e-3"),
        "mg/L": Decimal("1e-3"),
        "mg/dL": Decimal("1e-2"),
        "g/L": Decimal("1"),
        "mg/mL": Decimal("1"),
        "kg/m^3": Decimal("1"),
        "g/dL": Decimal("10"),
        "g/mL": Decimal("1000"),
    },
    # Molar concentration base unit: mol/L (M)
    "molar_concentration": {
        "fM": Decimal("1e-15"),
        "fmol/L": Decimal("1e-15"),
        "pM": Decimal("1e-12"),
        "pmol/L": Decimal("1e-12"),
        "nM": Decimal("1e-9"),
        "nmol/L": Decimal("1e-9"),
        "μM": Decimal("1e-6"),
        "μmol/L": Decimal("1e-6"),
        "mM": Decimal("1e-3"),
        "mmol/L": Decimal("1e-3"),
        "μmol/mL": Decimal("1e-3"),
        "M": Decimal("1"),
        "mol/L": Decimal("1"),
        "mmol/mL": Decimal("1"),
    },
    # Mass fraction base unit: g/g
    "mass_fraction": {
        "ng/kg": Decimal("1e-12"),
        "pg/g": Decimal("1e-12"),
        "μg/kg": Decimal("1e-9"),
        "ng/g": Decimal("1e-9"),
        "mg/kg": Decimal("1e-6"),
        "μg/g": Decimal("1e-6"),
        "g/kg": Decimal("1e-3"),
        "mg/g": Decimal("1e-3"),
        "wt%": Decimal("1e-2"),
        "g/100g": Decimal("1e-2"),
        "g/g": Decimal("1"),
    },
    # Dimensionless proportion base unit: fraction (1)
    "dimensionless_ratio": {
        "ppb_ratio": Decimal("1e-9"),
        "ppm_ratio": Decimal("1e-6"),
        "bps": Decimal("1e-4"),
        "‰": Decimal("1e-3"),
        "%": Decimal("1e-2"),
        "fraction": Decimal("1"),
        "ratio": Decimal("1"),
    },
    # Dose / body-mass normalized concentration base unit: g/kg_bw
    "dose_mass_per_mass": {
        "μg/kg_bw": Decimal("1e-6"),
        "mg/kg_bw": Decimal("1e-3"),
        "g/kg_bw": Decimal("1"),
    },
    # Amount of substance base unit: mol
    "amount": {
        "pmol": Decimal("1e-12"),
        "nmol": Decimal("1e-9"),
        "μmol": Decimal("1e-6"),
        "mmol": Decimal("1e-3"),
        "mol": Decimal("1"),
    },
    # Electric current base unit: A
    "electric_current": {
        "pA": Decimal("1e-12"),
        "nA": Decimal("1e-9"),
        "μA": Decimal("1e-6"),
        "mA": Decimal("1e-3"),
        "A": Decimal("1"),
        "kA": Decimal("1e3"),
    },
    # Electric potential / voltage base unit: V
    "voltage": {
        "μV": Decimal("1e-6"),
        "mV": Decimal("1e-3"),
        "V": Decimal("1"),
        "kV": Decimal("1e3"),
    },
    # Electrochemical current density base unit: A/m^2
    # Exact SI factors: 1 mA/cm^2 = 1e-3 A / 1e-4 m^2 = 10 A/m^2; 1 A/cm^2 = 1e4 A/m^2.
    "current_density": {
        "nA/cm^2": Decimal("1e-5"),
        "μA/cm^2": Decimal("1e-2"),
        "mA/m^2": Decimal("1e-3"),
        "A/m^2": Decimal("1"),
        "mA/cm^2": Decimal("10"),
        "A/dm^2": Decimal("100"),
        "kA/m^2": Decimal("1e3"),
        "A/cm^2": Decimal("1e4"),
    },
    # Gravimetric current density / specific current base unit: A/g
    "gravimetric_current": {
        "mA/g": Decimal("1e-3"),
        "A/kg": Decimal("1e-3"),
        "A/g": Decimal("1"),
        "mA/mg": Decimal("1"),
    },
}

TEMPERATURE_UNITS = {"°C", "K", "°F"}

# Case-insensitive / spelling alias map -> canonical unit string
UNIT_ALIASES: Dict[str, str] = {
    # Mass
    "ug": "μg",
    "mcg": "μg",
    "microgram": "μg",
    "micrograms": "μg",
    "milligram": "mg",
    "milligrams": "mg",
    "gram": "g",
    "grams": "g",
    "kilogram": "kg",
    "kilograms": "kg",
    "nanogram": "ng",
    "picogram": "pg",
    "tonne": "t",
    "tonnes": "t",
    # Volume
    "ul": "μL",
    "μl": "μL",
    "microliter": "μL",
    "microlitre": "μL",
    "ml": "mL",
    "milliliter": "mL",
    "millilitre": "mL",
    "dl": "dL",
    "cl": "cL",
    "nl": "nL",
    "pl": "pL",
    "l": "L",
    "liter": "L",
    "litre": "L",
    "liters": "L",
    "litres": "L",
    "cc": "cm^3",
    "cm3": "cm^3",
    "m3": "m^3",
    "mm3": "mm^3",
    # Length
    "um": "μm",
    "micron": "μm",
    "microns": "μm",
    "micrometer": "μm",
    "micrometre": "μm",
    "angstrom": "Å",
    "angstroms": "Å",
    "a0": "Å",
    # Area
    "mm2": "mm^2",
    "cm2": "cm^2",
    "m2": "m^2",
    "km2": "km^2",
    # Time
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "mins": "min",
    "minute": "min",
    "minutes": "min",
    "hr": "h",
    "hrs": "h",
    "hour": "h",
    "hours": "h",
    "day": "d",
    "days": "d",
    "week": "wk",
    "weeks": "wk",
    "us": "μs",
    # Temperature
    "c": "°C",
    "°c": "°C",
    "℃": "°C",
    "degc": "°C",
    "deg c": "°C",
    "celsius": "°C",
    "k": "K",
    "kelvin": "K",
    "f": "°F",
    "°f": "°F",
    "℉": "°F",
    "degf": "°F",
    "deg f": "°F",
    "fahrenheit": "°F",
    # Pressure
    "pa": "Pa",
    "hpa": "hPa",
    "kpa": "kPa",
    "mpa": "MPa",
    "gpa": "GPa",
    "torr": "Torr",
    "mmhg": "mmHg",
    # Energy / Power / Freq
    "j": "J",
    "kj": "kJ",
    "mj": "MJ",
    "wh": "Wh",
    "kwh": "kWh",
    "ev": "eV",
    "kev": "keV",
    "mev": "MeV",
    "uw": "μW",
    "mw": "mW",
    "w": "W",
    "kw": "kW",
    "hz": "Hz",
    "khz": "kHz",
    "mhz": "MHz",
    "ghz": "GHz",
    # Mass concentration
    "mg/l": "mg/L",
    "mg l^-1": "mg/L",
    "mg*l^-1": "mg/L",
    "mg/dm^3": "mg/L",
    "ug/ml": "μg/mL",
    "μg/ml": "μg/mL",
    "mcg/ml": "μg/mL",
    "ug ml^-1": "μg/mL",
    "μg ml^-1": "μg/mL",
    "ug/l": "μg/L",
    "μg/l": "μg/L",
    "mcg/l": "μg/L",
    "ug l^-1": "μg/L",
    "μg l^-1": "μg/L",
    "ng/ml": "ng/mL",
    "ng ml^-1": "ng/mL",
    "ng/l": "ng/L",
    "ng l^-1": "ng/L",
    "pg/ml": "pg/mL",
    "pg/l": "pg/L",
    "fg/ml": "fg/mL",
    "mg/ml": "mg/mL",
    "mg ml^-1": "mg/mL",
    "g/l": "g/L",
    "g l^-1": "g/L",
    "g/ml": "g/mL",
    "mg/dl": "mg/dL",
    "g/dl": "g/dL",
    "ug/dl": "μg/dL",
    "μg/dl": "μg/dL",
    "ng/dl": "ng/dL",
    "kg/m3": "kg/m^3",
    "kg/m^3": "kg/m^3",
    "kg m^-3": "kg/m^3",
    # Molar concentration
    "mol/l": "mol/L",
    "mol l^-1": "mol/L",
    "mmol/l": "mmol/L",
    "mmol l^-1": "mmol/L",
    "umol/l": "μmol/L",
    "μmol/l": "μmol/L",
    "umol l^-1": "μmol/L",
    "μmol l^-1": "μmol/L",
    "nmol/l": "nmol/L",
    "nmol l^-1": "nmol/L",
    "pmol/l": "pmol/L",
    "fmol/l": "fmol/L",
    "um": "μm",  # note: lowercase um defaults to length unless context/case says uM!
    "mm": "mm",
    "umol/ml": "μmol/mL",
    "μmol/ml": "μmol/mL",
    "mmol/ml": "mmol/mL",
    # Mass fraction
    "ug/g": "μg/g",
    "μg/g": "μg/g",
    "ug/kg": "μg/kg",
    "μg/kg": "μg/kg",
    "mg/kg": "mg/kg",
    "mg kg^-1": "mg/kg",
    "mg/g": "mg/g",
    "mg g^-1": "mg/g",
    "g/kg": "g/kg",
    "ng/g": "ng/g",
    "ng/kg": "ng/kg",
    "pg/g": "pg/g",
    "wt %": "wt%",
    "% w/w": "wt%",
    "%(w/w)": "wt%",
    "w/w%": "wt%",
    "ppm (w/w)": "mg/kg",
    "ppm w/w": "mg/kg",
    "ppm_ww": "mg/kg",
    "ppb (w/w)": "μg/kg",
    "ppb w/w": "μg/kg",
    "ppb_ww": "μg/kg",
    "ppm (w/v)": "mg/L",
    "ppm w/v": "mg/L",
    "ppm_wv": "mg/L",
    "ppb (w/v)": "μg/L",
    "ppb w/v": "μg/L",
    "ppb_wv": "μg/L",
    # Ratios
    "pct": "%",
    "percent": "%",
    "percentage": "%",
    "permille": "‰",
    "per mille": "‰",
    "proportion": "fraction",
    "unitless": "fraction",
    "dimensionless": "fraction",
    # Amount
    "umol": "μmol",
    # Electrochemical / Current density & electrical units
    "ma/cm2": "mA/cm^2",
    "ma/cm^2": "mA/cm^2",
    "ma cm-2": "mA/cm^2",
    "ma cm^-2": "mA/cm^2",
    "ma*cm^-2": "mA/cm^2",
    "a/m2": "A/m^2",
    "a/m^2": "A/m^2",
    "a m-2": "A/m^2",
    "a m^-2": "A/m^2",
    "a*m^-2": "A/m^2",
    "ua/cm2": "μA/cm^2",
    "μa/cm2": "μA/cm^2",
    "ua/cm^2": "μA/cm^2",
    "μa/cm^2": "μA/cm^2",
    "ua cm-2": "μA/cm^2",
    "μa cm-2": "μA/cm^2",
    "ua cm^-2": "μA/cm^2",
    "μa cm^-2": "μA/cm^2",
    "na/cm2": "nA/cm^2",
    "na/cm^2": "nA/cm^2",
    "a/cm2": "A/cm^2",
    "a/cm^2": "A/cm^2",
    "a cm-2": "A/cm^2",
    "a cm^-2": "A/cm^2",
    "ma/m2": "mA/m^2",
    "ma/m^2": "mA/m^2",
    "ma m-2": "mA/m^2",
    "ma m^-2": "mA/m^2",
    "ka/m2": "kA/m^2",
    "ka/m^2": "kA/m^2",
    "a/dm2": "A/dm^2",
    "a/dm^2": "A/dm^2",
    "ma/g": "mA/g",
    "ma g^-1": "mA/g",
    "ma g-1": "mA/g",
    "a/g": "A/g",
    "a g^-1": "A/g",
    "a g-1": "A/g",
    "ma/mg": "mA/mg",
    "a/kg": "A/kg",
    "uv": "μV",
    "μv": "μV",
    "mv": "mV",
    "kv": "kV",
}

# Case-sensitive aliases that must NOT be lowercased before checking (e.g. mM vs mm, uM vs um, MW vs mW, M vs m).
CASE_SENSITIVE_ALIASES: Dict[str, str] = {
    "M": "M",
    "mM": "mM",
    "uM": "μM",
    "μM": "μM",
    "µM": "μM",
    "nM": "nM",
    "pM": "pM",
    "fM": "fM",
    "MW": "MW",
    "mW": "mW",
    "uW": "μW",
    "μW": "μW",
    "m": "m",
    "mm": "mm",
    "um": "μm",
    "μm": "μm",
    "µm": "μm",
    "nm": "nm",
    "pm": "pm",
    "mJ": "mJ",
    "MJ": "MJ",
    "mHz": "mHz",
    "MHz": "MHz",
    "mPa": "mPa",
    "MPa": "MPa",
    "L": "L",
    "mL": "mL",
    "uL": "μL",
    "μL": "μL",
    "µL": "μL",
    "dL": "dL",
    "cL": "cL",
    "nL": "nL",
    "pL": "pL",
    "K": "K",
    "s": "s",
    "ms": "ms",
    "us": "μs",
    "μs": "μs",
    "ns": "ns",
    "A": "A",
    "mA": "mA",
    "uA": "μA",
    "μA": "μA",
    "µA": "μA",
    "nA": "nA",
    "pA": "pA",
    "kA": "kA",
    "V": "V",
    "mV": "mV",
    "uV": "μV",
    "μV": "μV",
    "µV": "μV",
    "kV": "kV",
}

# Build reverse lookup: canonical_unit -> (dimension, factor)
_UNIT_TO_DIM: Dict[str, Tuple[str, Decimal]] = {}
for _dim, _table in LINEAR_UNITS.items():
    for _u, _fac in _table.items():
        _UNIT_TO_DIM[_u] = (_dim, _fac)

_SUPERSCRIPT_MAP = str.maketrans(
    {
        "⁰": "^0",
        "¹": "^1",
        "²": "^2",
        "³": "^3",
        "⁴": "^4",
        "⁵": "^5",
        "⁶": "^6",
        "⁷": "^7",
        "⁸": "^8",
        "⁹": "^9",
        "⁻": "^-",
    }
)


def _normalize_superscripts(s: str) -> str:
    # Convert sequences like L⁻¹ or m⁻³ -> L^-1, m^-3 cleanly.
    s = s.replace("⁻¹", "^-1").replace("⁻²", "^-2").replace("⁻³", "^-3")
    s = s.replace("²", "^2").replace("³", "^3").replace("¹", "^1")
    return s


def canonicalize_unit(raw_unit: Optional[str]) -> Dict[str, Any]:
    """Canonicalize unit spelling, Unicode micro/degree symbols, mojibake, and spacing."""
    if raw_unit is None:
        return {"raw": "", "canonical": "", "changed": False, "reason": "empty"}
    raw_str = str(raw_unit)
    if not raw_str.strip():
        return {"raw": raw_str, "canonical": "", "changed": raw_str != "", "reason": "empty"}

    reasons: List[str] = []
    s = raw_str.strip()
    if s != raw_str:
        reasons.append("trimmed_whitespace")

    s_fixed, reps = repair_mojibake_text(s)
    if reps:
        s = s_fixed
        reasons.append("repaired_mojibake")

    # Normalize full-width characters and zero-width chars while preserving Greek mu & degree.
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\u00a0", " ")
    # Convert full-width ASCII digits/letters/slashes/percents only.
    s_chars: List[str] = []
    for ch in s:
        if 0xFF01 <= ord(ch) <= 0xFF5E:
            s_chars.append(chr(ord(ch) - 0xFEE0))
            if "fullwidth_normalized" not in reasons:
                reasons.append("fullwidth_normalized")
        else:
            s_chars.append(ch)
    s = "".join(s_chars)

    # Normalize micro sign (U+00B5) -> Greek small letter mu (U+03BC).
    if "\u00b5" in s:
        s = s.replace("\u00b5", "\u03bc")
        reasons.append("micro_sign_to_greek_mu")

    # Normalize degree Celsius/Fahrenheit single-codepoint symbols.
    if "℃" in s:
        s = s.replace("℃", "°C")
        reasons.append("celsius_symbol_normalized")
    if "℉" in s:
        s = s.replace("℉", "°F")
        reasons.append("fahrenheit_symbol_normalized")

    # Strip surrounding brackets/parentheses like "[mg/L]" or "(mg/L)".
    if len(s) >= 2 and ((s[0] == "(" and s[-1] == ")") or (s[0] == "[" and s[-1] == "]")):
        s = s[1:-1].strip()
        reasons.append("stripped_unit_brackets")

    s = _normalize_superscripts(s)
    s = s.replace("·", " ").replace("⋅", " ").replace("•", " ")
    s = re.sub(r"\s+per\s+", "/", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*/\s*", "/", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Exact case-sensitive match first (critical for mM vs mm, uM vs um, MW vs mW).
    if s in CASE_SENSITIVE_ALIASES:
        canon = CASE_SENSITIVE_ALIASES[s]
        if canon != raw_str.strip():
            reasons.append("case_sensitive_alias")
        return {"raw": raw_str, "canonical": canon, "changed": canon != raw_str, "reason": "+".join(reasons) or "unchanged"}

    if s in _UNIT_TO_DIM or s in TEMPERATURE_UNITS:
        return {"raw": raw_str, "canonical": s, "changed": s != raw_str, "reason": "+".join(reasons) or "unchanged"}

    # Check case-insensitive alias table.
    low = s.lower()
    if low in UNIT_ALIASES:
        canon = UNIT_ALIASES[low]
        if canon != s:
            reasons.append("alias_normalized")
        return {"raw": raw_str, "canonical": canon, "changed": canon != raw_str, "reason": "+".join(reasons) or "unchanged"}

    # Handle "mg L^-1", "mA cm^-2", "mA cm-2", "kg m^-3" generic negative-exponent patterns.
    m_neg = re.match(r"^([A-Za-zμ%]+)\s+([A-Za-zμ]+)\^?-([123])$", s)
    if m_neg:
        exp = m_neg.group(3)
        rewritten = f"{m_neg.group(1)}/{m_neg.group(2)}" if exp == "1" else f"{m_neg.group(1)}/{m_neg.group(2)}^{exp}"
        sub = canonicalize_unit(rewritten)
        if sub["canonical"] in _UNIT_TO_DIM:
            reasons.append("negative_exponent_to_slash")
            return {
                "raw": raw_str,
                "canonical": sub["canonical"],
                "changed": True,
                "reason": "+".join(reasons),
            }

    # Unknown unit: preserve normalized spelling honestly without guessing.
    return {
        "raw": raw_str,
        "canonical": s,
        "changed": s != raw_str,
        "reason": "+".join(reasons) if reasons else "unrecognized_preserved",
    }


def get_unit_dimension(unit_str: str) -> Optional[str]:
    canon = canonicalize_unit(unit_str)["canonical"]
    if canon in TEMPERATURE_UNITS:
        return "temperature"
    if canon in _UNIT_TO_DIM:
        return _UNIT_TO_DIM[canon][0]
    return None


def format_decimal_clean(val: Decimal, max_decimals: Optional[int] = None) -> str:
    """Format Decimal without floating-point artifacts or unnecessary trailing zeros."""
    with localcontext() as ctx:
        ctx.prec = 28
        d = val
        if max_decimals is not None:
            q = Decimal(10) ** (-int(max_decimals))
            d = d.quantize(q)
        if d == 0:
            return "0"
        # Use fixed-point formatting for normal magnitudes, scientific for extreme magnitudes.
        abs_d = abs(d)
        if Decimal("1e-6") <= abs_d < Decimal("1e12"):
            s = format(d.normalize(), "f")
            if "." in s:
                s = s.rstrip("0").rstrip(".")
            return "0" if s in ("-0", "") else s
        s = format(d.normalize(), "E")
        return s


def _convert_temperature(val: Decimal, src: str, dst: str) -> Tuple[Decimal, Decimal, str]:
    """Return (converted, round_trip_back, formula_str) for temperature units."""
    with localcontext() as ctx:
        ctx.prec = 28
        # Step 1: src -> °C
        if src == "°C":
            c_val = val
        elif src == "K":
            c_val = val - Decimal("273.15")
        elif src == "°F":
            c_val = (val - Decimal("32")) * Decimal("5") / Decimal("9")
        else:
            raise ValueError(f"Unsupported temperature unit: {src}")

        # Step 2: °C -> dst
        if dst == "°C":
            out = c_val
        elif dst == "K":
            out = c_val + Decimal("273.15")
        elif dst == "°F":
            out = c_val * Decimal("9") / Decimal("5") + Decimal("32")
        else:
            raise ValueError(f"Unsupported temperature unit: {dst}")

        # Inverse: dst -> °C -> src
        if dst == "°C":
            c_back = out
        elif dst == "K":
            c_back = out - Decimal("273.15")
        else:
            c_back = (out - Decimal("32")) * Decimal("5") / Decimal("9")

        if src == "°C":
            back = c_back
        elif src == "K":
            back = c_back + Decimal("273.15")
        else:
            back = c_back * Decimal("9") / Decimal("5") + Decimal("32")

        formula = f"affine_temperature({src} -> {dst})"
        return out, back, formula


def convert_value(
    value: Decimal,
    from_unit: str,
    to_unit: str,
    *,
    custom_factors: Optional[List[Dict[str, Any]]] = None,
    molecular_weight_g_mol: Optional[Any] = None,
    max_decimals: Optional[int] = None,
) -> Dict[str, Any]:
    """Convert a Decimal value from `from_unit` to `to_unit` with round-trip verification.

    Never guesses molecular weight or incompatible dimensions; returns explicit failure status.
    """
    src_info = canonicalize_unit(from_unit)
    dst_info = canonicalize_unit(to_unit)
    src = src_info["canonical"]
    dst = dst_info["canonical"]

    if not src or not dst:
        return {
            "ok": False,
            "status": "missing_unit",
            "from_unit_raw": from_unit,
            "from_unit": src,
            "to_unit": dst,
            "converted_decimal": None,
            "converted_str": None,
            "formula": None,
            "round_trip_ok": False,
            "reason": "Source or target unit is empty.",
        }

    if src == dst:
        return {
            "ok": True,
            "status": "identity",
            "from_unit_raw": from_unit,
            "from_unit": src,
            "to_unit": dst,
            "converted_decimal": value,
            "converted_str": format_decimal_clean(value, max_decimals=max_decimals),
            "factor": "1",
            "formula": f"{src} -> {dst} (identity)",
            "round_trip_ok": True,
            "round_trip_abs_err": "0",
            "unit_spelling_normalized": src_info["changed"],
        }

    with localcontext() as ctx:
        ctx.prec = 28

        # 1. Explicit custom conversion factors from workorder/rules take priority.
        if custom_factors:
            for rule in custom_factors:
                r_from = canonicalize_unit(str(rule.get("from", "")))["canonical"]
                r_to = canonicalize_unit(str(rule.get("to", "")))["canonical"]
                if r_from == src and r_to == dst:
                    factor = Decimal(str(rule["factor"]))
                    offset = Decimal(str(rule.get("offset", "0")))
                    if factor == 0:
                        return {
                            "ok": False,
                            "status": "invalid_custom_factor",
                            "from_unit_raw": from_unit,
                            "from_unit": src,
                            "to_unit": dst,
                            "converted_decimal": None,
                            "converted_str": None,
                            "formula": None,
                            "round_trip_ok": False,
                            "reason": "Custom conversion factor cannot be zero.",
                        }
                    out = value * factor + offset
                    back = (out - offset) / factor
                    err = abs(back - value)
                    tol = max(Decimal("1e-18"), abs(value) * Decimal("1e-15"))
                    return {
                        "ok": True,
                        "status": "converted_custom",
                        "from_unit_raw": from_unit,
                        "from_unit": src,
                        "to_unit": dst,
                        "converted_decimal": out,
                        "converted_str": format_decimal_clean(out, max_decimals=max_decimals),
                        "factor": format_decimal_clean(factor),
                        "formula": f"x * {format_decimal_clean(factor)} + {format_decimal_clean(offset)} (custom)",
                        "round_trip_ok": err <= tol,
                        "round_trip_abs_err": format_decimal_clean(err),
                        "unit_spelling_normalized": src_info["changed"],
                    }

        # 2. Affine temperature conversions.
        if src in TEMPERATURE_UNITS and dst in TEMPERATURE_UNITS:
            out, back, formula = _convert_temperature(value, src, dst)
            err = abs(back - value)
            tol = max(Decimal("1e-18"), abs(value) * Decimal("1e-15"))
            return {
                "ok": True,
                "status": "converted_affine",
                "from_unit_raw": from_unit,
                "from_unit": src,
                "to_unit": dst,
                "converted_decimal": out,
                "converted_str": format_decimal_clean(out, max_decimals=max_decimals),
                "factor": None,
                "formula": formula,
                "round_trip_ok": err <= tol,
                "round_trip_abs_err": format_decimal_clean(err),
                "unit_spelling_normalized": src_info["changed"],
            }

        # 3. Medium-aware handling for bare ppm / ppb / ppt (aqueous mg/L vs solid mg/kg vs ratio).
        if src.lower() in ("ppm", "ppb", "ppt"):
            dst_entry_p = _UNIT_TO_DIM.get(dst)
            if dst_entry_p:
                dst_dim_p, dst_fac_p = dst_entry_p
                scale_map = {"ppm": Decimal("1e-6"), "ppb": Decimal("1e-9"), "ppt": Decimal("1e-12")}
                p_fac = scale_map[src.lower()]
                if dst_dim_p in ("mass_fraction", "dimensionless_ratio"):
                    factor = p_fac / dst_fac_p
                    out = value * factor
                    back = out / factor
                    err = abs(back - value)
                    tol = max(Decimal("1e-18"), abs(value) * Decimal("1e-15"))
                    return {
                        "ok": True,
                        "status": "converted_linear" if factor != Decimal("1") else "equivalent_unit",
                        "from_unit_raw": from_unit,
                        "from_unit": src.lower(),
                        "to_unit": dst,
                        "dimension": dst_dim_p,
                        "converted_decimal": out,
                        "converted_str": format_decimal_clean(out, max_decimals=max_decimals),
                        "factor": format_decimal_clean(factor),
                        "formula": f"x * {format_decimal_clean(factor)} ({src.lower()} -> {dst}, {dst_dim_p})",
                        "round_trip_ok": err <= tol,
                        "round_trip_abs_err": format_decimal_clean(err),
                        "unit_spelling_normalized": src_info["changed"],
                    }
                if dst_dim_p == "mass_concentration":
                    return {
                        "ok": False,
                        "status": "ambiguous_unit_medium",
                        "from_unit_raw": from_unit,
                        "from_unit": src.lower(),
                        "to_unit": dst,
                        "converted_decimal": None,
                        "converted_str": None,
                        "formula": None,
                        "round_trip_ok": False,
                        "reason": (
                            f"Bare '{src.lower()}' is medium-dependent: aqueous mass_concentration assumes density 1 kg/L "
                            f"(1 ppm = 1 mg/L, 1 ppb = 1 μg/L), whereas solid mass_fraction means 1 ppm = 1 mg/kg. "
                            f"Confirm via explicit custom_unit_factors in workorder or specify 'ppm (w/v)' / 'ppm (w/w)'."
                        ),
                    }

        # 4. Linear same-dimension conversions.
        src_entry = _UNIT_TO_DIM.get(src)
        dst_entry = _UNIT_TO_DIM.get(dst)

        if src_entry and dst_entry:
            src_dim, src_fac = src_entry
            dst_dim, dst_fac = dst_entry

            if src_dim == dst_dim:
                factor = src_fac / dst_fac
                out = value * factor
                back = out / factor
                err = abs(back - value)
                tol = max(Decimal("1e-18"), abs(value) * Decimal("1e-15"))
                return {
                    "ok": True,
                    "status": "converted_linear" if factor != Decimal("1") else "equivalent_unit",
                    "from_unit_raw": from_unit,
                    "from_unit": src,
                    "to_unit": dst,
                    "dimension": src_dim,
                    "converted_decimal": out,
                    "converted_str": format_decimal_clean(out, max_decimals=max_decimals),
                    "factor": format_decimal_clean(factor),
                    "formula": f"x * {format_decimal_clean(factor)} ({src} -> {dst})",
                    "round_trip_ok": err <= tol,
                    "round_trip_abs_err": format_decimal_clean(err),
                    "unit_spelling_normalized": src_info["changed"],
                }

            # 4. Molar <-> Mass concentration ONLY when molecular weight (g/mol) is explicitly given.
            if {src_dim, dst_dim} == {"molar_concentration", "mass_concentration"}:
                if molecular_weight_g_mol is None or str(molecular_weight_g_mol).strip() == "":
                    return {
                        "ok": False,
                        "status": "requires_molecular_weight",
                        "from_unit_raw": from_unit,
                        "from_unit": src,
                        "to_unit": dst,
                        "converted_decimal": None,
                        "converted_str": None,
                        "formula": None,
                        "round_trip_ok": False,
                        "reason": f"Converting {src} ({src_dim}) to {dst} ({dst_dim}) requires explicit molecular_weight_g_mol in dictionary/rules.",
                    }
                try:
                    mw = Decimal(str(molecular_weight_g_mol))
                    if mw <= 0:
                        raise InvalidOperation("MW must be positive")
                except InvalidOperation:
                    return {
                        "ok": False,
                        "status": "invalid_molecular_weight",
                        "from_unit_raw": from_unit,
                        "from_unit": src,
                        "to_unit": dst,
                        "converted_decimal": None,
                        "converted_str": None,
                        "formula": None,
                        "round_trip_ok": False,
                        "reason": f"Invalid molecular_weight_g_mol: {molecular_weight_g_mol}",
                    }
                if src_dim == "molar_concentration":
                    # value (src) -> mol/L -> g/L -> dst
                    factor = (src_fac * mw) / dst_fac
                    formula = f"x * ({format_decimal_clean(src_fac)} * MW[{format_decimal_clean(mw)}] / {format_decimal_clean(dst_fac)})"
                else:
                    # value (src) -> g/L -> mol/L -> dst
                    factor = src_fac / (mw * dst_fac)
                    formula = f"x * ({format_decimal_clean(src_fac)} / (MW[{format_decimal_clean(mw)}] * {format_decimal_clean(dst_fac)}))"
                out = value * factor
                back = out / factor
                err = abs(back - value)
                tol = max(Decimal("1e-18"), abs(value) * Decimal("1e-15"))
                return {
                    "ok": True,
                    "status": "converted_mw",
                    "from_unit_raw": from_unit,
                    "from_unit": src,
                    "to_unit": dst,
                    "dimension": f"{src_dim}->{dst_dim}",
                    "converted_decimal": out,
                    "converted_str": format_decimal_clean(out, max_decimals=max_decimals),
                    "factor": format_decimal_clean(factor),
                    "formula": formula,
                    "round_trip_ok": err <= tol,
                    "round_trip_abs_err": format_decimal_clean(err),
                    "unit_spelling_normalized": src_info["changed"],
                }

            return {
                "ok": False,
                "status": "dimension_mismatch",
                "from_unit_raw": from_unit,
                "from_unit": src,
                "to_unit": dst,
                "converted_decimal": None,
                "converted_str": None,
                "formula": None,
                "round_trip_ok": False,
                "reason": f"Incompatible unit dimensions: {src} ({src_dim}) vs {dst} ({dst_dim}).",
            }

        unknowns = []
        if not src_entry and src not in TEMPERATURE_UNITS:
            unknowns.append(f"source='{src}'")
        if not dst_entry and dst not in TEMPERATURE_UNITS:
            unknowns.append(f"target='{dst}'")
        return {
            "ok": False,
            "status": "unknown_unit",
            "from_unit_raw": from_unit,
            "from_unit": src,
            "to_unit": dst,
            "converted_decimal": None,
            "converted_str": None,
            "formula": None,
            "round_trip_ok": False,
            "reason": f"Unrecognized unit(s) without custom conversion factor: {', '.join(unknowns)}.",
        }
