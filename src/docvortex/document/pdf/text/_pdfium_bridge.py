"""核验当前 ctypes ABI 后借用函数地址；不重载运行库，不缓存文档或原生地址。"""

import ctypes as ct
from _ctypes import CFuncPtr

import pypdfium2 as pdfium
import pypdfium2.raw as raw

from ...._compute_backend import get_native
from ..pdfium import pdfium_guard

_CALLS = 0
_EMPTY_PAGES = 0
_UNAVAILABLE_REASON = "not probed"


def _standard_character_symbols():
    """核验字符读取所需 ABI，并返回函数强引用和 Rust 可调用的地址。"""
    if ct.sizeof(raw.FS_RECTF) != 16 or any(
        getattr(raw.FS_RECTF, name).offset != offset for name, offset in (("left", 0), ("top", 4), ("right", 8), ("bottom", 12))
    ):
        return None, "FS_RECTF ABI mismatch"
    args = (raw.FPDF_TEXTPAGE, ct.c_int)
    double_pointer = ct.POINTER(ct.c_double)
    specs = (
        ("FPDFText_GetUnicode", ct.c_uint, args),
        ("FPDFText_GetCharAngle", ct.c_float, args),
        ("FPDFText_GetLooseCharBox", ct.c_int, (*args, ct.POINTER(raw.FS_RECTF))),
        ("FPDFText_GetCharBox", ct.c_int, (*args, double_pointer, double_pointer, double_pointer, double_pointer)),
        ("FPDFText_GetFontInfo", ct.c_ulong, (*args, ct.c_void_p, ct.c_ulong, ct.POINTER(ct.c_int))),
        ("FPDFText_GetFontSize", ct.c_double, args),
        ("FPDFText_GetFontWeight", ct.c_int, args),
        ("FPDFText_GetTextObject", raw.FPDF_PAGEOBJECT, args),
        ("FPDFTextObj_GetTextRenderMode", ct.c_int, (raw.FPDF_PAGEOBJECT,)),
        ("FPDFText_GetCharOrigin", ct.c_int, (*args, double_pointer, double_pointer)),
        ("FPDFText_IsGenerated", ct.c_int, args),
        ("FPDFTextObj_GetFont", raw.FPDF_FONT, (raw.FPDF_PAGEOBJECT,)),
        ("FPDFFont_GetIsEmbedded", ct.c_int, (raw.FPDF_FONT,)),
        ("FPDFFont_GetFontData", ct.c_int, (raw.FPDF_FONT, ct.POINTER(ct.c_ubyte), ct.c_size_t, ct.POINTER(ct.c_size_t))),
        ("FPDFText_HasUnicodeMapError", ct.c_int, args),
    )
    functions, addresses = [], []
    for name, result, arguments in specs:
        function = getattr(raw, name, None)
        if (
            not isinstance(function, CFuncPtr)
            or function.restype is not result
            or tuple(function.argtypes or ()) != arguments
            or getattr(function, "errcheck", None) is not None
        ):
            return None, f"unsupported symbol or ABI: {name}"
        functions.append(function)
        addresses.append(ct.cast(function, ct.c_void_p).value)
    return (functions, addresses), None


def _typography_symbols():
    """核验排版事实读取所需的五个符号 ABI，顺序与 Rust char_typography 一致。"""
    args = (raw.FPDF_TEXTPAGE, ct.c_int)
    specs = (
        ("FPDFText_GetMatrix", ct.c_int, (*args, ct.POINTER(raw.FS_MATRIX))),
        ("FPDFText_GetTextObject", raw.FPDF_PAGEOBJECT, args),
        ("FPDFTextObj_GetFont", raw.FPDF_FONT, (raw.FPDF_PAGEOBJECT,)),
        ("FPDFFont_GetIsEmbedded", ct.c_int, (raw.FPDF_FONT,)),
        ("FPDFText_GetFontInfo", ct.c_ulong, (*args, ct.c_void_p, ct.c_ulong, ct.POINTER(ct.c_int))),
    )
    functions, addresses = [], []
    for name, result, arguments in specs:
        function = getattr(raw, name, None)
        if (
            not isinstance(function, CFuncPtr)
            or function.restype is not result
            or tuple(function.argtypes or ()) != arguments
            or getattr(function, "errcheck", None) is not None
        ):
            return None, f"unsupported typography symbol or ABI: {name}"
        functions.append(function)
        addresses.append(ct.cast(function, ct.c_void_p).value)
    return (functions, addresses), None


def read_native_char_typography(textpage):
    """在同一 textpage 和锁内批量读取排版事实；返回 (records, fonts) 纯数值结构。"""
    global _CALLS, _EMPTY_PAGES, _UNAVAILABLE_REASON
    native = get_native()
    if type(textpage) is not pdfium.PdfTextPage or not textpage.raw:
        _UNAVAILABLE_REASON = "nonstandard or closed text page"
        raise RuntimeError(_UNAVAILABLE_REASON)
    with pdfium_guard():
        count = textpage.count_chars()
        if count < 0:
            _UNAVAILABLE_REASON = "negative character count"
            raise RuntimeError(_UNAVAILABLE_REASON)
        # 零字符页没有可借用的函数地址，直接返回空快照并计入空页统计。
        if count == 0:
            _EMPTY_PAGES += 1
            _UNAVAILABLE_REASON = None
            return (), ()
    symbols, reason = _typography_symbols()
    if symbols is None:
        _UNAVAILABLE_REASON = reason
        raise RuntimeError(reason)
    functions, addresses = symbols
    # 本地列表在原生调用结束前保留函数强引用；textpage 参数保留页面及运行库生命周期。
    with pdfium_guard():
        try:
            result = native.read_pdfium_char_typography(addresses, ct.cast(textpage.raw, ct.c_void_p).value, count)
        except native.PdfiumReadError as exc:
            raise pdfium.PdfiumError(str(exc)) from exc
    _CALLS += 1
    _UNAVAILABLE_REASON = None
    return result
