"""读取协议 54 时由独立参考实现核实的非 PDF 结果，不执行历史算法。"""

from dataclasses import asdict
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path


@lru_cache(maxsize=1)
def nonpdf_golden() -> dict:
    """每个进程只解压一次定值，保留各候选分数、坐标和失败位置。"""
    path = Path(__file__).parent / "fixtures" / "native_nonpdf_54.json.gz"
    return json.loads(gzip.decompress(path.read_bytes()))


def case_key(*args) -> str:
    """按输入内容索引同类定值，不依赖测试运行顺序和平台路径。"""
    return hashlib.sha256(json.dumps(args, separators=(",", ":")).encode()).hexdigest()


def _drop_block_ids(node: object) -> None:
    """block_id 是生产者记账而非文档内容（8d9db09 口径），不进指纹比对。"""
    if isinstance(node, dict):
        node.pop("block_id", None)
        for value in node.values():
            _drop_block_ids(value)
    elif isinstance(node, list):
        for value in node:
            _drop_block_ids(value)


def public_evidence(result) -> dict:
    """保留两层公开结构、素材摘要和诊断，只排除包版本与动态创建的工作簿时间。"""
    model = result.model_json.model_dump(mode="json")
    middle = result.middle_json.model_dump(mode="json")
    # 上游定值冻结时还没有 block_id 字段；按 EPUB 指纹同法剔除后再比对。
    _drop_block_ids(model)
    _drop_block_ids(middle)
    for obj in (model, middle):
        metadata = obj["metadata"]
        del metadata["producer"]["version"]
        if metadata["file_suffix"] == "xlsx":
            for field in ("created_at", "modified_at"):
                metadata["document"].pop(field, None)
    return {
        # 真实 OFD 的模型层内嵌数百 KB 图片，冻结摘要可避免再次存入测试包。
        "model_sha256": hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest(),
        "middle": middle,
        "assets": {key: hashlib.sha256(value).hexdigest() for key, value in result.assets.items()},
        "diagnostics": [asdict(item) for item in result.diagnostics],
    }
