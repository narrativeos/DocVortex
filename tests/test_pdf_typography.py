"""docvortex_typography v1 的物化验收：六件套取值域、降级面与向后兼容。

对应 ADR docs/dev-notes/typography-materialization-2026-12-11.md 的 D2/D3/D4/D7：
- 逐字段 source 对象与 weight 档位 {0,400,500,700}；
- size_pt 归一（demo1 的原始 1.0 字号必须被 Tm/CTM 修正）；
- 中文论文4 的非嵌入 CID 走 droid-cjk-substitute 且 font_embedded=false；
- 栅格页不落键；页选择保留源页号；批次合并与 bundle 往返无损。
"""

import json
from pathlib import Path

import pytest

from docvortex import load_bundle, parse
from docvortex.document.pdf.typography import (
    SUBSTITUTE_FAMILY_NAME,
    TYPOGRAPHY_EXTENSION,
    extract_typography,
    map_weight_tier,
    merge_typography_extensions,
    read_typography_extension,
    remap_typography_pages,
)
from docvortex.schema import MiddleJson

_DEMO = Path(__file__).parents[1] / "demo" / "pdfs"
_SIZE_ENUM = {"pdf-native", "droid-cjk-substitute", "bbox-proxy", "office-style", "visual-proxy"}


def _parse(name: str, **kwargs):
    return parse(_DEMO / name, file_suffix="pdf", parse_mode="txt", **kwargs)


# --------------------------------------------------------------------------- #
# 物化层纯函数
# --------------------------------------------------------------------------- #


def test_weight_tier_mapping_is_exact_table() -> None:
    """档位映射按精确查表；文档级常量 425/455/480 与缺失一律 unknown。"""
    assert map_weight_tier(700) == 700
    assert map_weight_tier(900) == 700
    assert map_weight_tier(500) == 500
    assert map_weight_tier(400) == 400
    assert map_weight_tier(300) == 400
    for raw in (0, 425, 455, 480, 600, 1001, -1, None, 400.0, "700"):
        assert map_weight_tier(raw) == 0


def test_raw_family_field_keeps_prefix_and_nulls_only_undecodable_without_substitute() -> None:
    """font_family_raw 保留子集前缀；不可解码且无替代才为 null。"""
    from docvortex.document.pdf.typography import _raw_family_field

    assert _raw_family_field(b"BCDEEE+KaiTi", False) == "BCDEEE+KaiTi"
    assert _raw_family_field(b"\xff\xfe garbage", False) is None
    assert _raw_family_field(b"\xff\xfe garbage", True) is not None


# --------------------------------------------------------------------------- #
# 真实语料物化
# --------------------------------------------------------------------------- #


def test_demo1_normalizes_legacy_unit_font_sizes() -> None:
    """demo1 的 PDFium 原始字号恒 1.0；协议里的 size_pt 必须是归一后的真实 pt。"""
    result = _parse("demo1.pdf")
    extension = result.middle_json.extensions[TYPOGRAPHY_EXTENSION]
    read_typography_extension(result.middle_json)
    sizes = [run["size_pt"] for page in extension["pages"] for run in page["runs"]]
    assert sizes and all(size is not None and size > 1.0 for size in sizes)
    # 未归一原始值禁止透传：demo1 全部字符 raw size 都是 1.0。
    assert all(round(size, 1) != 1.0 for size in sizes)


def test_caibao1_reports_embedded_subset_fonts() -> None:
    """caibao1 的 KaiTi 实为嵌入子集：raw 保留 BCDEEE+ 前缀且 font_embedded 为真。"""
    result = _parse("caibao1.pdf")
    extension = result.middle_json.extensions[TYPOGRAPHY_EXTENSION]
    runs = [run for page in extension["pages"] for run in page["runs"]]
    embedded = [run for run in runs if run.get("font_embedded") is True]
    assert embedded
    assert any("+KaiTi" in (run["font_family_raw"] or "") for run in embedded)
    assert all(run["source"].get("family") in (None, "pdf-native", "droid-cjk-substitute") for run in runs)


def test_unembedded_cjk_names_surface_as_substitute() -> None:
    """中文论文4 的非嵌入 CID 字体走 Droid 替代：source 标记且 font_embedded 为假。"""
    result = _parse("中文论文4.pdf")
    extension = result.middle_json.extensions[TYPOGRAPHY_EXTENSION]
    runs = [run for page in extension["pages"] for run in page["runs"]]
    substituted = [run for run in runs if run["source"].get("family") == "droid-cjk-substitute"]
    assert substituted
    assert all(run["font_family"] == SUBSTITUTE_FAMILY_NAME and run["font_embedded"] is False for run in substituted)


def test_raster_document_omits_typography_key() -> None:
    """纯栅格页没有字体 run；DocVortex v1 不落空的 typography 键。"""
    result = _parse("small_ocr.pdf")
    assert TYPOGRAPHY_EXTENSION not in result.middle_json.extensions


def test_page_selection_keeps_source_indices() -> None:
    """页选择下的排版记录映射回源页号，越界页号不出现。"""
    result = _parse("demo1.pdf", page_range="1-3", keep_model_json=True)
    extension = result.middle_json.extensions[TYPOGRAPHY_EXTENSION]
    indices = [page["page_idx"] for page in extension["pages"]]
    assert indices and all(idx in (0, 1, 2) for idx in indices)
    assert indices == sorted(set(indices))
    if result.model_json is not None:
        assert result.model_json.extensions[TYPOGRAPHY_EXTENSION] == extension


def test_extension_is_deterministic_across_parses() -> None:
    """同一文档两次解析产出完全一致的排版扩展。"""
    first = _parse("demo2.pdf").middle_json.extensions[TYPOGRAPHY_EXTENSION]
    second = _parse("demo2.pdf").middle_json.extensions[TYPOGRAPHY_EXTENSION]
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


# --------------------------------------------------------------------------- #
# 协议兼容：2.1 协议身份、往返无损、老消费者忽略
# --------------------------------------------------------------------------- #


def test_schema_identity_stays_2_0_and_roundtrip_is_lossless() -> None:
    """协议身份随上游升级到 2.1（视觉组分离）；扩展经序列化往返后逐字节一致。"""
    result = _parse("demo2.pdf")
    middle = result.middle_json
    assert middle.schema_id == "docvortex.middle" and middle.schema_version == "2.1"
    restored = MiddleJson.from_dict(json.loads(middle.to_json()))
    assert restored.extensions[TYPOGRAPHY_EXTENSION] == middle.extensions[TYPOGRAPHY_EXTENSION]
    assert restored.to_dict() == middle.to_dict()


def test_legacy_consumers_ignore_missing_key() -> None:
    """去掉扩展键的 2.1 文档仍可严格读取，页面结构不受影响。"""
    middle = _parse("demo2.pdf").middle_json
    payload = middle.to_dict()
    payload["extensions"].pop(TYPOGRAPHY_EXTENSION)
    restored = MiddleJson.from_dict(payload)
    assert TYPOGRAPHY_EXTENSION not in restored.extensions
    assert [page.page_idx for page in restored.pages] == [page.page_idx for page in middle.pages]


def test_bundle_roundtrip_retains_typography(tmp_path) -> None:
    """bundle 往返后排版扩展原样保留。"""
    result = _parse("demo2.pdf")
    bundle = tmp_path / "bundle"
    result.save_bundle(bundle)
    restored = load_bundle(bundle)
    assert restored.middle_json.extensions[TYPOGRAPHY_EXTENSION] == result.middle_json.extensions[TYPOGRAPHY_EXTENSION]


# --------------------------------------------------------------------------- #
# 批次与页选择辅助
# --------------------------------------------------------------------------- #


def _typography_page(idx: int, family: str = "Arial") -> dict:
    return {
        "page_idx": idx,
        "runs": [
            {
                "bbox": [0.1, 0.1, 0.5, 0.2],
                "char_count": 3,
                "font_family_raw": f"AAAAAA+{family}",
                "font_family": family,
                "size_pt": 10.5,
                "weight": 400,
                "font_embedded": True,
                "source": {"family": "pdf-native", "size": "pdf-native", "weight": "pdf-native"},
            }
        ],
    }


def _batch(pages: list[dict], *, typography: bool = True, tier: str = "standard") -> dict:
    """构造 merge/remap 助手消费的扩展映射（顶层键与文档 extensions 同形）。"""
    extensions = {"mineru": {"tier": tier, "parse_mode": "txt"}}
    if typography:
        extensions[TYPOGRAPHY_EXTENSION] = {"version": 1, "pages": pages}
    return extensions


def test_remap_and_merge_follow_layout_semantics() -> None:
    """局部页号映射与批次合并沿 layout 先例：右批优先、异类扩展拒绝。"""
    local = _batch([_typography_page(0), _typography_page(1)])
    remapped = remap_typography_pages(local[TYPOGRAPHY_EXTENSION], [5, 7])
    assert [page["page_idx"] for page in remapped["pages"]] == [5, 7]

    merged = merge_typography_extensions(_batch([_typography_page(0)]), _batch([_typography_page(1)]))
    assert [page["page_idx"] for page in merged[TYPOGRAPHY_EXTENSION]["pages"]] == [0, 1]

    # 右批覆盖同页；异类扩展（tier 不同）拒绝合并。
    left, right = _batch([_typography_page(1, "Arial")], tier="flash"), _batch([_typography_page(1, "Times")], tier="flash")
    merged = merge_typography_extensions(left, right)
    runs = merged[TYPOGRAPHY_EXTENSION]["pages"][0]["runs"]
    assert runs[0]["font_family"] == "Times"
    with pytest.raises(ValueError):
        merge_typography_extensions(_batch([], tier="flash"), _batch([], tier="standard"))

    # 当前批次没有该键时，选中页的旧排版事实被剔除。
    merged = merge_typography_extensions(
        _batch([_typography_page(0), _typography_page(1)]),
        _batch([], typography=False),
        current_page_indices=[0],
    )
    assert [page["page_idx"] for page in merged[TYPOGRAPHY_EXTENSION]["pages"]] == [1]


def test_merge_rejects_unsupported_version() -> None:
    """批次里出现非 v1 排版记录时显式失败，不静默丢弃。"""
    broken = _batch([_typography_page(0)])
    broken[TYPOGRAPHY_EXTENSION]["version"] = 2
    with pytest.raises(ValueError):
        merge_typography_extensions(broken, _batch([_typography_page(1)]))


def test_extract_reports_unavailable_pages_without_blocking(monkeypatch) -> None:
    """单页失败进入诊断而不阻断整本；成功页照常记录。"""
    from docvortex.document.pdf import PDFDocument

    with PDFDocument(str(_DEMO / "demo1.pdf")) as document:
        original = document.get_page_chars_with_geometry

        def flaky(page_idx):
            if page_idx == 0:
                raise OSError("injected page failure")
            return original(page_idx)

        monkeypatch.setattr(document, "get_page_chars_with_geometry", flaky)
        extension, diagnostics = extract_typography(document, [0, 1])
    assert len(diagnostics) == 1 and diagnostics[0].code == "pdf_typography_unavailable"
    assert [page["page_idx"] for page in extension["pages"]] == [1]


@pytest.mark.parametrize("name", ("demo1.pdf", "demo2.pdf", "caibao1.pdf", "中文论文.pdf", "中文论文4.pdf"))
def test_corpus_runs_satisfy_field_contract(name: str) -> None:
    """全部文本层语料的 run 通过严格字段校验，source/weight 取值域不越界。"""
    middle = _parse(name).middle_json
    extension = middle.extensions[TYPOGRAPHY_EXTENSION]
    read_typography_extension(middle)
    for page in extension["pages"]:
        for run in page["runs"]:
            assert run["weight"] in (0, 400, 500, 700)
            for field, provenance in run["source"].items():
                assert provenance in _SIZE_ENUM
                assert {"family": "font_family", "size": "size_pt", "weight": "weight"}[field] in run
