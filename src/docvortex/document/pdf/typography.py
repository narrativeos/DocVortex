"""排版扩展 docvortex_typography v1 的物化层：把 PDFium 文本层事实归一成六件套。

ADR（docs/dev-notes/typography-materialization-2026-12-11.md）定稿的口径：

- 六件套按 run 输出：font_family_raw / font_family / size_pt / weight /
  font_embedded / source（逐字段来源对象）。
- size_pt 恒为归一化 pt 值（>1.0，0.1 pt 取整），矩阵缩放来自 FPDFText_GetMatrix，
  缺失或退化时回退 tight bbox 高度并标 source=size 的 bbox-proxy。
- font_family 去 [A-Z0-9]{6}+ 子集前缀；非嵌入 + droid-cjk-v1 规则命中时填替代族名
  并标 droid-cjk-substitute（替代命中 ≠ 原文真实字体）。
- weight 收紧为 {0, 400, 500, 700} 档位，0 兼作 unknown 哨兵，不透传原始常量。
- 只覆盖文本层页；栅格页与 Office 的视觉代理/继承链走后续 extension 版本。
"""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy

from ...result import Diagnostic
from ...schema import MiddleJson

TYPOGRAPHY_EXTENSION = "docvortex_typography"
TYPOGRAPHY_EXTENSION_VERSION = 1

# 替代命中时写入的规范族名（droid-cjk-v1 策略的公开身份，ADR D2）。
SUBSTITUTE_FAMILY_NAME = "Droid Sans Fallback"

_SOURCE_ENUM = frozenset({"pdf-native", "droid-cjk-substitute", "bbox-proxy", "office-style", "visual-proxy"})
_WEIGHT_TIERS = frozenset({0, 400, 500, 700})
# 精确查表：700/900 → bold，500 → medium，400/300 → normal；
# 0、425/455/480 等文档级常量与缺失值一律 unknown（ADR D3.3）。
_WEIGHT_LEVELS = {700: 700, 900: 700, 500: 500, 400: 400, 300: 400}
_SUBSET_PREFIX = re.compile(r"^[A-Z0-9]{6}\+")


def _round_size_pt(value: float) -> float:
    """字号归一到 0.1 pt，四舍五入且半点向上（沿 docvortex_layout 尺寸取整先例）。"""
    return math.floor(value * 10 + 0.5) / 10


def map_weight_tier(raw: object) -> int:
    """把 PDFium 原始字重映射为 {0,400,500,700} 档位；未收录常量归 unknown。"""
    if type(raw) is int and raw in _WEIGHT_LEVELS:
        return _WEIGHT_LEVELS[raw]
    return 0


def _decoded_family(raw: bytes) -> str | None:
    """原始字体名按 UTF-8 严格解码；不可解码返回 None（ADR 的 U+FFFD 判据）。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _normalized_family(name: str) -> str | None:
    """去嵌入子集前缀后非空才算规范族名；残留替换符视为不可解码。"""
    stripped = _SUBSET_PREFIX.sub("", name)
    if not stripped or "\ufffd" in stripped or not stripped.isprintable():
        return None
    return stripped


def _raw_family_field(raw: bytes, substituted: bool) -> str | None:
    """font_family_raw 保留子集前缀供溯源；仅整体不可解码且无替代时置 null。"""
    decodable = _decoded_family(raw)
    if decodable is not None:
        return decodable
    if substituted:
        return raw.decode("utf-8", errors="replace")
    return None


def _normalize_bbox(box: tuple[float, float, float, float], width: float, height: float) -> list[float]:
    """把视觉页面坐标的 tight 并集框归一到 0-1（夹取越界），与 Block bbox 同约定。"""

    def clamp(value: float) -> float:
        return round(min(max(value, 0.0), 1.0), 6)

    return [
        clamp(box[0] / width),
        clamp(box[1] / height),
        clamp(box[2] / width),
        clamp(box[3] / height),
    ]


def _page_typography_facts(document, local_index: int):
    """在页面锁内读取本页排版事实；返回 (records, fonts)，与字符索引对齐。"""
    from .text._pdfium_bridge import read_native_char_typography

    with document._open_page(local_index) as page:
        textpage = page.get_textpage()
        try:
            return read_native_char_typography(textpage)
        finally:
            textpage.close()


def _page_typography_runs(document, local_index: int) -> list[dict]:
    """读取一页的可见文本字符并聚成 typography run；几何不可得时抛异常供上层降级。"""
    # 替代判定复用 droid-cjk-v1 的族名/编码规则（charset 传 0 走名称识别路径）。
    from .font_runtime import _cjk_charset

    chars = document.get_page_chars_with_geometry(local_index).chars
    width, height = document.page_size(local_index)
    if not (width > 0 and height > 0):
        raise ValueError("page size unavailable for typography")
    records, fonts = _page_typography_facts(document, local_index)
    runs: list[dict] = []
    for char in chars:
        text = char["char"]
        if not text or text.isspace():
            continue
        tight = char.get("tight_bbox")
        if tight is None:
            continue
        char_idx = char["char_idx"]
        if not (type(char_idx) is int and 0 <= char_idx < len(records)):
            continue
        scale, embedded, font_id = records[char_idx]
        raw_name = fonts[font_id][0]
        substituted = embedded is False and _cjk_charset(raw_name, 0) is not None
        if substituted:
            family = SUBSTITUTE_FAMILY_NAME
            family_source = "droid-cjk-substitute"
        else:
            decodable = _decoded_family(raw_name)
            family = _normalized_family(decodable) if decodable is not None else None
            family_source = "pdf-native" if family is not None else None
        raw_family = _raw_family_field(raw_name, substituted)

        size_pt = None
        size_source = None
        raw_size = char["font"].get("size")
        if scale is not None and type(raw_size) is float and math.isfinite(raw_size) and raw_size > 0:
            candidate = _round_size_pt(raw_size * scale)
            if candidate > 1.0:
                size_pt, size_source = candidate, "pdf-native"
        if size_pt is None:
            # 矩阵不可用时回退 tight bbox 高度；已知偏差（含上下延伸）不做 v1 校正。
            box_height = tight[3] - tight[1]
            if math.isfinite(box_height) and box_height > 0:
                candidate = _round_size_pt(box_height)
                if candidate > 1.0:
                    size_pt, size_source = candidate, "bbox-proxy"

        weight = map_weight_tier(char["font"].get("weight"))
        weight_source = "pdf-native" if weight else None

        key = (font_id, size_pt, weight, family)
        if runs and runs[-1]["_key"] == key:
            run = runs[-1]
            box = run["_box"]
            run["_box"] = (
                min(box[0], tight[0]),
                min(box[1], tight[1]),
                max(box[2], tight[2]),
                max(box[3], tight[3]),
            )
            run["char_count"] += 1
            continue

        source = {}
        if family_source is not None:
            source["family"] = family_source
        if size_source is not None:
            source["size"] = size_source
        if weight_source is not None:
            source["weight"] = weight_source
        run = {
            "_key": key,
            "_box": tuple(tight),
            "bbox": _normalize_bbox(tight, width, height),
            "char_count": 1,
            "font_family_raw": raw_family,
            "font_family": family,
            "size_pt": size_pt,
            "weight": weight,
            "source": source,
        }
        if embedded is not None:
            run["font_embedded"] = bool(embedded)
        runs.append(run)
    for run in runs:
        run["_box"] = _normalize_bbox(run["_box"], width, height)
    # 私有聚合键不进协议载荷；输出只保留字段表定稿的键。
    return [{key: value for key, value in run.items() if not key.startswith("_")} for run in runs]


def extract_typography(document, page_indices: list[int] | None) -> tuple[dict, tuple[Diagnostic, ...]]:
    """记录已选页面的排版事实并把局部页号映射回源文档页号；单页失败不阻断整本。"""
    indices = list(range(document.page_count)) if page_indices is None else list(page_indices)
    pages: list[dict] = []
    diagnostics: list[Diagnostic] = []
    for local_index, page_index in enumerate(indices):
        try:
            runs = _page_typography_runs(document, local_index)
        except Exception as exc:
            diagnostics.append(Diagnostic("pdf_typography_unavailable", f"page_idx={page_index}: {exc}", page_index))
            continue
        if runs:
            pages.append({"page_idx": page_index, "runs": runs})
    return {"version": TYPOGRAPHY_EXTENSION_VERSION, "pages": pages}, tuple(diagnostics)


def remap_typography_pages(extension: dict, page_indices: list[int] | None) -> dict:
    """复制局部页排版记录并映射为源页号；越界页号显式失败而不是猜测。"""
    copied = deepcopy(extension)
    if page_indices:
        for page in copied.get("pages", []):
            local_idx = page["page_idx"]
            if not 0 <= local_idx < len(page_indices):
                raise ValueError(f"Typography page_idx={local_idx} is outside page_index_map")
            page["page_idx"] = page_indices[local_idx]
    return copied


def merge_typography_extensions(previous: dict, current: dict, current_page_indices: list[int] | None = None) -> dict:
    """合并同源批次排版事实；重复页以后一批为准，其余产品扩展必须一致。"""
    left, right = deepcopy(previous), deepcopy(current)
    left_typography, right_typography = left.pop(TYPOGRAPHY_EXTENSION, None), right.pop(TYPOGRAPHY_EXTENSION, None)
    if json.dumps(left, sort_keys=True) != json.dumps(right, sort_keys=True):
        raise ValueError("Incompatible document extensions")
    typographies = [item for item in (left_typography, right_typography) if item is not None]
    if typographies:
        pages: dict[int, dict] = {}
        for typography in typographies:
            if (
                not isinstance(typography, dict)
                or type(typography.get("version")) is not int
                or typography["version"] != TYPOGRAPHY_EXTENSION_VERSION
            ):
                raise ValueError("Unsupported typography extension in batch")
            if typography is right_typography and current_page_indices is not None:
                for idx in current_page_indices:
                    pages.pop(idx, None)
            for page in typography.get("pages", []):
                keep = (
                    typography is not right_typography
                    or current_page_indices is None
                    or page["page_idx"] in current_page_indices
                )
                if keep:
                    pages[page["page_idx"]] = page
        if right_typography is None and current_page_indices is not None:
            for idx in current_page_indices:
                pages.pop(idx, None)
        left[TYPOGRAPHY_EXTENSION] = {
            "version": TYPOGRAPHY_EXTENSION_VERSION,
            "pages": [pages[idx] for idx in sorted(pages)],
        }
    return left


def read_typography_extension(middle: MiddleJson) -> dict:
    """严格读取排版扩展并校验 v1 结构，供宿主与消费者测试复用。"""
    extension = middle.extensions.get(TYPOGRAPHY_EXTENSION)
    if not isinstance(extension, dict):
        raise ValueError(f"Missing extensions.{TYPOGRAPHY_EXTENSION}; reparse the source PDF")
    if type(extension.get("version")) is not int or extension["version"] != TYPOGRAPHY_EXTENSION_VERSION:
        raise ValueError(f"Unsupported {TYPOGRAPHY_EXTENSION} version")
    pages = extension.get("pages")
    if not isinstance(pages, list):
        raise ValueError(f"{TYPOGRAPHY_EXTENSION}.pages must be a list")
    seen: set[int] = set()
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("Typography page entry must be an object")
        page_idx = page.get("page_idx")
        if type(page_idx) is not int or page_idx < 0 or page_idx in seen:
            raise ValueError(f"Invalid or duplicate typography page_idx={page_idx}")
        seen.add(page_idx)
        for run in page.get("runs", []):
            _validate_run(run)
    return extension


def _validate_run(run: dict) -> None:
    """校验单个 run 的类型与取值域；缺失语义按 ADR 字段表放宽。"""
    if not isinstance(run, dict):
        raise ValueError("Typography run must be an object")
    bbox = run.get("bbox")
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 or value > 1 for value in bbox)
    ):
        raise ValueError(f"Invalid typography bbox: {bbox}")
    count = run.get("char_count")
    if type(count) is not int or count < 1:
        raise ValueError(f"Invalid typography char_count: {count}")
    for field in ("font_family_raw", "font_family"):
        value = run.get(field)
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"Invalid typography {field}: {value!r}")
    size = run.get("size_pt")
    if size is not None and (type(size) not in (int, float) or size <= 1.0):
        raise ValueError(f"Invalid typography size_pt: {size}")
    weight = run.get("weight")
    if weight not in _WEIGHT_TIERS or type(weight) is not int:
        raise ValueError(f"Invalid typography weight: {weight}")
    embedded = run.get("font_embedded")
    if embedded is not None and type(embedded) is not bool:
        raise ValueError(f"Invalid typography font_embedded: {embedded}")
    source = run.get("source")
    if not isinstance(source, dict):
        raise ValueError(f"Invalid typography source: {source}")
    for field, value in source.items():
        if field not in ("family", "size", "weight") or value not in _SOURCE_ENUM:
            raise ValueError(f"Invalid typography source entry: {field}={value}")


__all__ = [
    "TYPOGRAPHY_EXTENSION",
    "TYPOGRAPHY_EXTENSION_VERSION",
    "SUBSTITUTE_FAMILY_NAME",
    "extract_typography",
    "remap_typography_pages",
    "merge_typography_extensions",
    "read_typography_extension",
    "map_weight_tier",
]
