"""Exact 50-digit Decimal unit conversion with case-sensitive SI prefixes, affine/ratio conflict guards, and ULP-aware round-trip verification."""

from __future__ import annotations

import re
from decimal import Decimal, getcontext
from typing import Any, Dict, List, Optional, Tuple

getcontext().prec = 50

# Case-sensitive canonical aliases (NEVER lowercase SI prefix letters: M != m, G != g, K != k, P != p!)
_EXACT_ALIASES: Dict[str, str] = {
    "M": "mol/L", "mM": "mmol/L", "uM": "umol/L", "nM": "nmol/L", "pM": "pmol/L",
    "MW": "MW", "kW": "kW", "W": "W", "mW": "mW", "uW": "uW", "GW": "GW",
    "MPa": "MPa", "GPa": "GPa", "kPa": "kPa", "Pa": "Pa", "mPa": "mPa",
    "MJ": "MJ", "GJ": "GJ", "kJ": "kJ", "J": "J", "mJ": "mJ", "uJ": "uJ",
    "GHz": "GHz", "MHz": "MHz", "kHz": "kHz", "Hz": "Hz", "mHz": "mHz",
    "MV": "MV", "kV": "kV", "V": "V", "mV": "mV", "uV": "uV",
    "kA": "kA", "A": "A", "mA": "mA", "uA": "uA", "nA": "nA", "pA": "pA",
    "mm": "mm", "cm": "cm", "m": "m", "km": "km", "um": "um", "nm": "nm", "pm": "pm",
    "s": "s", "ms": "ms", "us": "us", "ns": "ns",
    "K": "K", "C": "degC", "F": "degF", "degC": "degC", "degF": "degF",
    "kg/m3": "kg/m^3", "kg m-3": "kg/m^3", "kg·m-3": "kg/m^3", "kg*m-3": "kg/m^3",
    "mA/cm2": "mA/cm^2", "mA·cm-2": "mA/cm^2", "mA*cm-2": "mA/cm^2",
    "uA/cm2": "uA/cm^2", "uA·cm-2": "uA/cm^2",
    "A/cm2": "A/cm^2", "A/m2": "A/m^2", "mA/m2": "mA/m^2",
    "mm2": "mm^2", "cm2": "cm^2", "m2": "m^2", "m3": "m^3",
}

# Strictly non-SI-prefixed word aliases (safe to match case-insensitively with zero prefix collision)
_SAFE_WORD_ALIASES: Dict[str, str] = {
    "celsius": "degC", "degc": "degC", "fahrenheit": "degF", "degf": "degF", "kelvin": "K",
    "bar": "bar", "mbar": "mbar", "atm": "atm", "mmhg": "mmHg", "psi": "psi",
    "cal": "cal", "kcal": "kcal", "ev": "eV", "kwh": "kWh",
    "ppb": "ppb", "ppm": "ppm", "%": "%", "pct": "%", "percent": "%", "1": "1",
    "sec": "s", "secs": "s", "second": "s", "seconds": "s",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
    "day": "d", "days": "d", "wk": "wk", "week": "wk", "weeks": "wk",
    "yr": "yr", "year": "yr", "years": "yr",
    "mcg": "ug", "mcg/l": "ug/L", "mcg/dl": "ug/dL", "mcg/ml": "ug/mL", "mcg/kg": "ug/kg",
}

# (dimension, linear_factor_to_SI_base)
_LINEAR_UNITS: Dict[str, Tuple[str, Decimal]] = {
    # mass -> g
    "pg": ("mass", Decimal("1e-12")), "ng": ("mass", Decimal("1e-9")), "ug": ("mass", Decimal("1e-6")),
    "mg": ("mass", Decimal("1e-3")), "g": ("mass", Decimal("1")), "kg": ("mass", Decimal("1e3")),
    "t": ("mass", Decimal("1e6")),
    # volume -> L
    "nL": ("volume", Decimal("1e-9")), "uL": ("volume", Decimal("1e-6")), "mL": ("volume", Decimal("1e-3")),
    "cL": ("volume", Decimal("1e-2")), "dL": ("volume", Decimal("1e-1")), "L": ("volume", Decimal("1")),
    "kL": ("volume", Decimal("1e3")), "m^3": ("volume", Decimal("1e3")),
    # length -> m
    "pm": ("length", Decimal("1e-12")), "nm": ("length", Decimal("1e-9")), "um": ("length", Decimal("1e-6")),
    "mm": ("length", Decimal("1e-3")), "cm": ("length", Decimal("1e-2")), "m": ("length", Decimal("1")),
    "km": ("length", Decimal("1e3")),
    # area -> m^2
    "mm^2": ("area", Decimal("1e-6")), "cm^2": ("area", Decimal("1e-4")), "m^2": ("area", Decimal("1")),
    # time -> s
    "ns": ("time", Decimal("1e-9")), "us": ("time", Decimal("1e-6")), "ms": ("time", Decimal("1e-3")),
    "s": ("time", Decimal("1")), "min": ("time", Decimal("60")), "h": ("time", Decimal("3600")),
    "d": ("time", Decimal("86400")), "wk": ("time", Decimal("604800")), "yr": ("time", Decimal("31557600")),
    # pressure -> Pa
    "mPa": ("pressure", Decimal("1e-3")), "Pa": ("pressure", Decimal("1")), "kPa": ("pressure", Decimal("1e3")),
    "MPa": ("pressure", Decimal("1e6")), "GPa": ("pressure", Decimal("1e9")), "bar": ("pressure", Decimal("1e5")),
    "mbar": ("pressure", Decimal("1e2")), "atm": ("pressure", Decimal("101325")),
    "mmHg": ("pressure", Decimal("133.32236842105263")), "psi": ("pressure", Decimal("6894.757293168361")),
    # energy -> J
    "uJ": ("energy", Decimal("1e-6")), "mJ": ("energy", Decimal("1e-3")), "J": ("energy", Decimal("1")),
    "kJ": ("energy", Decimal("1e3")), "MJ": ("energy", Decimal("1e6")), "GJ": ("energy", Decimal("1e9")),
    "cal": ("energy", Decimal("4.184")), "kcal": ("energy", Decimal("4184")),
    "eV": ("energy", Decimal("1.602176634e-19")), "kWh": ("energy", Decimal("3.6e6")),
    # power -> W
    "uW": ("power", Decimal("1e-6")), "mW": ("power", Decimal("1e-3")), "W": ("power", Decimal("1")),
    "kW": ("power", Decimal("1e3")), "MW": ("power", Decimal("1e6")), "GW": ("power", Decimal("1e9")),
    # frequency -> Hz
    "mHz": ("frequency", Decimal("1e-3")), "Hz": ("frequency", Decimal("1")), "kHz": ("frequency", Decimal("1e3")),
    "MHz": ("frequency", Decimal("1e6")), "GHz": ("frequency", Decimal("1e9")),
    # mass_conc -> g/L (strict case-sensitive prefixes: Mg/L = 1e6 g/L != mg/L = 1e-3 g/L!)
    "pg/L": ("mass_conc", Decimal("1e-12")), "pg/mL": ("mass_conc", Decimal("1e-9")),
    "ng/L": ("mass_conc", Decimal("1e-9")), "ng/dL": ("mass_conc", Decimal("1e-8")), "ng/mL": ("mass_conc", Decimal("1e-6")),
    "ug/L": ("mass_conc", Decimal("1e-6")), "ug/dL": ("mass_conc", Decimal("1e-5")), "ug/mL": ("mass_conc", Decimal("1e-3")),
    "mg/L": ("mass_conc", Decimal("1e-3")), "mg/dL": ("mass_conc", Decimal("1e-2")), "mg/mL": ("mass_conc", Decimal("1")),
    "g/L": ("mass_conc", Decimal("1")), "g/dL": ("mass_conc", Decimal("10")), "g/mL": ("mass_conc", Decimal("1e3")),
    "kg/L": ("mass_conc", Decimal("1e3")), "kg/m^3": ("mass_conc", Decimal("1")),
    # molar_conc -> mol/L
    "pmol/L": ("molar_conc", Decimal("1e-12")), "nmol/L": ("molar_conc", Decimal("1e-9")),
    "umol/L": ("molar_conc", Decimal("1e-6")), "mmol/L": ("molar_conc", Decimal("1e-3")), "mol/L": ("molar_conc", Decimal("1")),
    # electric current -> A
    "pA": ("current", Decimal("1e-12")), "nA": ("current", Decimal("1e-9")), "uA": ("current", Decimal("1e-6")),
    "mA": ("current", Decimal("1e-3")), "A": ("current", Decimal("1")), "kA": ("current", Decimal("1e3")),
    # current_density -> A/m^2
    "uA/cm^2": ("current_density", Decimal("1e-2")), "mA/cm^2": ("current_density", Decimal("10")), "A/cm^2": ("current_density", Decimal("1e4")),
    "mA/m^2": ("current_density", Decimal("1e-3")), "A/m^2": ("current_density", Decimal("1")),
    # voltage -> V
    "uV": ("voltage", Decimal("1e-6")), "mV": ("voltage", Decimal("1e-3")), "V": ("voltage", Decimal("1")),
    "kV": ("voltage", Decimal("1e3")), "MV": ("voltage", Decimal("1e6")),
    # mass_fraction -> 1
    "ppb": ("mass_fraction", Decimal("1e-9")), "ug/kg": ("mass_fraction", Decimal("1e-9")),
    "ppm": ("mass_fraction", Decimal("1e-6")), "mg/kg": ("mass_fraction", Decimal("1e-6")), "ug/g": ("mass_fraction", Decimal("1e-6")),
    "mg/g": ("mass_fraction", Decimal("1e-3")), "g/kg": ("mass_fraction", Decimal("1e-3")),
    "%": ("ratio", Decimal("1e-2")), "1": ("ratio", Decimal("1")),
}
_TEMP_UNITS = {"degC", "K", "degF"}

_DENOM_LITER_RE = re.compile(r"/([muncd]?)l$")


def format_decimal(val: Decimal, max_decimals: Optional[int] = None) -> str:
    """Lossless decimal formatting without calling .normalize() (preserves >50-digit integers X25)."""
    if max_decimals is not None:
        q = Decimal(10) ** (-int(max_decimals))
        val = val.quantize(q)
    if val == 0:
        return "0"
    s = format(val, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def quantize_checked(val: Decimal, max_decimals: Optional[int]) -> Dict[str, Any]:
    """Uniform quantization helper across all numeric/censor branches detecting non-zero -> 0 loss (X06/X07)."""
    exact_str = format_decimal(val, None)
    display_str = format_decimal(val, max_decimals)
    rtz_loss = (val != 0) and (Decimal(display_str) == 0)
    return {"exact_str": exact_str, "display_str": display_str, "rounding_to_zero_loss": rtz_loss}


def canonicalize_unit(raw: Optional[str]) -> Dict[str, Any]:
    """Canonicalize unit tokens while strictly preserving SI prefix case (Mg/L != mg/L, mPa != MPa)."""
    if not raw or not str(raw).strip():
        return {"canonical": None, "dimension": None, "known": False}
    s = re.sub(r"\s+", " ", str(raw).strip())
    # Controlled glyph/superscript normalizations only (never lowercase SI prefix letters!)
    s = (
        s.replace("µ", "u")
        .replace("μ", "u")
        .replace("℃", "degC")
        .replace("°C", "degC")
        .replace("℉", "degF")
        .replace("°F", "degF")
        .replace("²", "^2")
        .replace("³", "^3")
        .replace("⁻²", "^-2")
        .replace("⁻³", "^-3")
        .replace("⁻¹", "^-1")
    )
    # Normalize lowercase liter symbol ONLY in controlled positions (/l, /ml, /dl, /ul, /nl, /cl, standalone l/ml/dl/ul/nl/cl)
    if s in ("l", "ml", "dl", "ul", "nl", "cl"):
        s = s[:-1] + "L"
    else:
        s = _DENOM_LITER_RE.sub(lambda m: f"/{m.group(1)}L", s)

    if s in _EXACT_ALIASES:
        canon = _EXACT_ALIASES[s]
    elif s in _LINEAR_UNITS or s in _TEMP_UNITS:
        canon = s
    else:
        low = s.lower()
        nosp = low.replace(" ", "")
        canon = _SAFE_WORD_ALIASES.get(low) or _SAFE_WORD_ALIASES.get(nosp) or s

    if canon in _LINEAR_UNITS:
        return {"canonical": canon, "dimension": _LINEAR_UNITS[canon][0], "known": True}
    if canon in _TEMP_UNITS:
        return {"canonical": canon, "dimension": "temperature", "known": True}
    return {"canonical": canon, "dimension": None, "known": False}


def is_recognized_unit(raw: Optional[str], custom_factors: Optional[List[Dict[str, Any]]] = None, extra_allowed: Optional[List[str]] = None) -> bool:
    """Return True only when `raw` is a known physical unit or explicitly declared in custom_factors/extra_allowed."""
    if not raw or not str(raw).strip():
        return False
    info = canonicalize_unit(raw)
    if info["known"]:
        return True
    canon = info["canonical"]
    for cf in custom_factors or []:
        if canonicalize_unit(str(cf.get("from", "")))["canonical"] == canon or canonicalize_unit(str(cf.get("to", "")))["canonical"] == canon:
            return True
    for ex in extra_allowed or []:
        if ex and canonicalize_unit(str(ex))["canonical"] == canon:
            return True
    return False


def _temp_to_k(v: Decimal, u: str) -> Decimal:
    if u == "K":
        return v
    if u == "degC":
        return v + Decimal("273.15")
    return (v - Decimal("32")) * Decimal("5") / Decimal("9") + Decimal("273.15")


def _k_to_temp(v: Decimal, u: str) -> Decimal:
    if u == "K":
        return v
    if u == "degC":
        return v - Decimal("273.15")
    return (v - Decimal("273.15")) * Decimal("9") / Decimal("5") + Decimal("32")


def _finish_conv(
    value: Decimal,
    out_exact: Decimal,
    back_fn,
    *,
    status: str,
    fu: str,
    tu: str,
    formula: str,
    max_decimals: Optional[int],
    slope_sign: int = 1,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    qinfo = quantize_checked(out_exact, max_decimals)
    exact_str = qinfo["exact_str"]
    deliv_str = qinfo["display_str"]
    deliv_dec = Decimal(deliv_str)
    rtz_loss = qinfo["rounding_to_zero_loss"]
    exact_err = abs(back_fn(out_exact) - value)
    deliv_err = abs(back_fn(deliv_dec) - value)
    exact_tol = max(Decimal("1e-9"), abs(value) * Decimal("1e-9"))
    if max_decimals is not None:
        half_ulp = (Decimal(10) ** (-int(max_decimals))) * Decimal("0.5")
        ulp_span = max(
            abs(back_fn(deliv_dec + half_ulp) - back_fn(deliv_dec)),
            abs(back_fn(deliv_dec - half_ulp) - back_fn(deliv_dec)),
        )
        deliv_tol = max(exact_tol, ulp_span * Decimal("1.000001") + Decimal("1e-9"))
    else:
        deliv_tol = exact_tol
    rt_ok = (exact_err <= exact_tol) and (deliv_err <= deliv_tol) and (not rtz_loss)
    res: Dict[str, Any] = {
        "ok": True,
        "status": status,
        "from_unit": fu,
        "to_unit": tu,
        "converted_decimal": out_exact,
        "exact_str": exact_str,
        "converted_str": deliv_str,
        "formula": formula,
        "slope_sign": slope_sign,
        "rounding_to_zero_loss": rtz_loss,
        "exact_round_trip_abs_err": float(exact_err),
        "round_trip_abs_err": float(deliv_err),
        "round_trip_ok": rt_ok,
    }
    if extra:
        res.update(extra)
    return res


def convert_decimal(
    value: Decimal,
    from_unit: str,
    to_unit: str,
    *,
    molecular_weight_g_mol: Optional[Any] = None,
    custom_factors: Optional[List[Dict[str, Any]]] = None,
    max_decimals: Optional[int] = None,
    is_interval_width: bool = False,
) -> Dict[str, Any]:
    """Convert `value` with exact 50-digit Decimal arithmetic and ULP-aware round-trip verification.

    When `is_interval_width=True` (SD, SE, uncertainty ± half-widths, or temperature differences ΔT),
    affine offsets (+273.15, +32, custom `offset`) are NEVER applied; only the positive linear scale
    factor |slope| is used (e.g. ±2.0 K -> ±2.0 degC, ±9 degF -> ±5 degC).
    """
    f_info = canonicalize_unit(from_unit)
    t_info = canonicalize_unit(to_unit)
    fu, tu = f_info["canonical"], t_info["canonical"]
    width_extra = {"is_interval_width": True} if is_interval_width else None

    # Check custom factors first (strict relative/exact conflict guard for SI linear units)
    for cf in custom_factors or []:
        c_from = canonicalize_unit(str(cf.get("from", "")))["canonical"]
        c_to = canonicalize_unit(str(cf.get("to", "")))["canonical"]
        if c_from == fu and c_to == tu and fu is not None and tu is not None:
            fac = Decimal(str(cf["factor"]))
            off = Decimal(str(cf.get("offset", 0)))
            if fac == 0:
                return {"ok": False, "status": "zero_conversion_factor", "from_unit": fu, "to_unit": tu}
            if f_info["known"] and t_info["known"] and f_info["dimension"] == t_info["dimension"] and f_info["dimension"] != "temperature" and not cf.get("override_builtin", False):
                si_ratio = _LINEAR_UNITS[fu][1] / _LINEAR_UNITS[tu][1]
                if off != 0 or abs(fac - si_ratio) > Decimal("1e-9"):
                    return {
                        "ok": False,
                        "status": "custom_factor_conflicts_si",
                        "from_unit": fu,
                        "to_unit": tu,
                        "detail": f"Custom factor ({format_decimal(fac)}) conflicts with SI ratio {format_decimal(si_ratio)} for {fu}->{tu}; set override_builtin=true if intentional.",
                    }
            if is_interval_width:
                slope = abs(fac)
                out_v = value * slope
                return _finish_conv(
                    value,
                    out_v,
                    lambda y: y / slope,
                    status="converted_custom_width",
                    fu=fu,
                    tu=tu,
                    formula=f"x * {format_decimal(slope)} (interval width)",
                    max_decimals=max_decimals,
                    slope_sign=1,
                    extra={"is_interval_width": True},
                )
            out_v = value * fac + off
            return _finish_conv(
                value,
                out_v,
                lambda y: (y - off) / fac,
                status="converted_custom",
                fu=fu,
                tu=tu,
                formula=f"x * {format_decimal(fac)} + {format_decimal(off)}",
                max_decimals=max_decimals,
                slope_sign=-1 if fac < 0 else 1,
            )

    if fu == tu and fu is not None:
        if not f_info["known"]:
            ext = {"verified_unit": False, "detail": f"Unit {fu!r} matches literally but is unrecognized in SI table."}
            if is_interval_width:
                ext["is_interval_width"] = True
            return _finish_conv(
                value,
                value,
                lambda y: y,
                status="identity_unverified_unit",
                fu=fu,
                tu=tu,
                formula="identity_unverified",
                max_decimals=max_decimals,
                extra=ext,
            )
        ext = {"verified_unit": True}
        if is_interval_width:
            ext["is_interval_width"] = True
        return _finish_conv(
            value,
            value,
            lambda y: y,
            status="identity",
            fu=fu,
            tu=tu,
            formula="identity",
            max_decimals=max_decimals,
            extra=ext,
        )

    if not f_info["known"] or not t_info["known"]:
        return {
            "ok": False,
            "status": "unknown_unit",
            "from_unit": fu,
            "to_unit": tu,
            "detail": f"Unrecognized unit in conversion {from_unit!r} -> {to_unit!r}; provide custom_unit_factors.",
        }

    fd, td = f_info["dimension"], t_info["dimension"]

    if fd == "temperature" and td == "temperature":
        if is_interval_width:
            if fu in ("K", "degC") and tu in ("K", "degC"):
                out_v = value
                back_fn = lambda y: y
                formula = f"interval_width({fu} -> {tu}: x * 1)"
            elif fu == "degF":
                out_v = value * Decimal(5) / Decimal(9)
                back_fn = lambda y: y * Decimal(9) / Decimal(5)
                formula = f"interval_width({fu} -> {tu}: x * 5/9)"
            else:
                out_v = value * Decimal(9) / Decimal(5)
                back_fn = lambda y: y * Decimal(5) / Decimal(9)
                formula = f"interval_width({fu} -> {tu}: x * 9/5)"
            return _finish_conv(
                value,
                out_v,
                back_fn,
                status="converted_affine_width",
                fu=fu,
                tu=tu,
                formula=formula,
                max_decimals=max_decimals,
                extra={"is_interval_width": True},
            )
        out_v = _k_to_temp(_temp_to_k(value, fu), tu)
        return _finish_conv(
            value,
            out_v,
            lambda y: _k_to_temp(_temp_to_k(y, tu), fu),
            status="converted_affine",
            fu=fu,
            tu=tu,
            formula=f"affine({fu} -> {tu})",
            max_decimals=max_decimals,
        )

    if (fu == "ppm" and td == "mass_conc") or (tu == "ppm" and fd == "mass_conc"):
        return {
            "ok": False,
            "status": "ambiguous_unit_medium",
            "from_unit": fu,
            "to_unit": tu,
            "detail": "ppm is mass fraction (mg/kg); converting to volumetric mass_conc requires explicit matrix density/custom factor.",
        }

    if {fd, td} == {"mass_conc", "molar_conc"}:
        if molecular_weight_g_mol is None:
            return {
                "ok": False,
                "status": "requires_molecular_weight",
                "from_unit": fu,
                "to_unit": tu,
                "detail": f"Cannot convert {fu} <-> {tu} without explicit molecular_weight_g_mol.",
            }
        mw = Decimal(str(molecular_weight_g_mol))
        if mw <= 0:
            return {"ok": False, "status": "invalid_molecular_weight", "from_unit": fu, "to_unit": tu, "detail": "molecular_weight_g_mol must be > 0."}
        f_fac = _LINEAR_UNITS[fu][1]
        t_fac = _LINEAR_UNITS[tu][1]
        if fd == "mass_conc":
            out_v = (value * f_fac / mw) / t_fac
            back_fn = lambda y: (y * t_fac * mw) / f_fac
            formula = f"(x * {format_decimal(f_fac)} / MW({format_decimal(mw)})) / {format_decimal(t_fac)}"
        else:
            out_v = (value * f_fac * mw) / t_fac
            back_fn = lambda y: (y * t_fac / mw) / f_fac
            formula = f"(x * {format_decimal(f_fac)} * MW({format_decimal(mw)})) / {format_decimal(t_fac)}"
        return _finish_conv(value, out_v, back_fn, status="converted_mw", fu=fu, tu=tu, formula=formula, max_decimals=max_decimals, extra=width_extra)

    if fd == td and fd is not None:
        f_fac = _LINEAR_UNITS[fu][1]
        t_fac = _LINEAR_UNITS[tu][1]
        ratio = f_fac / t_fac
        out_v = value * ratio
        return _finish_conv(
            value,
            out_v,
            lambda y: y / ratio,
            status="converted_linear",
            fu=fu,
            tu=tu,
            formula=f"x * {format_decimal(ratio)}",
            max_decimals=max_decimals,
            extra=width_extra,
        )

    return {
        "ok": False,
        "status": "dimension_mismatch",
        "from_unit": fu,
        "to_unit": tu,
        "detail": f"Incompatible physical dimensions: {fu} ({fd}) -> {tu} ({td}).",
    }
