# ADR（草案）：排版物化协议扩展 —— docvortex_typography 六件套

- 状态: **已接受**（2026-12-13 主人审毕，四个拍板点按草案通过；见文末拍板记录）
- 日期: 2026-12-11
- 关联: [ADR-0040 fork 产物标注](https://github.com/narrativeos/narrative-operator-MinerU/blob/main/docs/next/decisions/0040-fork-version-label.md)、
  MinerU ADR-0033（Middle JSON 2.0 行内 Span）、MinerU ADR-0042（按页解析分支与页级原始事实）、
  本仓 [JSON_PROTOCOL.md](../JSON_PROTOCOL.md)、[PDF_FONTS.md](../PDF_FONTS.md)、
  [rust-pdf-stage17 行内样式](rust-pdf-stage17-inline-styles.md)；
  MinerU 侧 `docs/next/middle-json/`（README / envelope / current-medium / rendering）。
- 证据: MinerU fork `typography-probe/REPORT.md`（2026-12-11，11 份语料可行性验证）。
- 落点: DocVortex 0.9+narrative（已定），MinerU 走现成钉版通道
  （0.8.6+narrative 先例，ADR-0040 标注机制不变）。

## 背景

排版风格提取要进 middle 协议。探针已证明链路可行：文本层页字体元数据物化 100%、
文本类块→字体 run 映射 100%、几何 tight_bbox 100% 可得；但三个坑必须在协议层解决，
不能透传原始值：

1. **size 未归一**：3/7 份文本层文档 PDFium 原始字号恒 1.0（缩放留在文本矩阵里）。
2. **family 不可解码/替代**：非嵌入 CID 字体名 74% 字符乱码，只能落 droid-cjk-v1 替代，
   而替代命中 ≠ 原文真实字体。
3. **weight 语义不统一**：恒 0 / 恒 425 / 恒 455 / 恒 480 都是"不可用"的文档级常量，
   700 才可靠判 bold。

裸三元组 `font_family/size_pt/weight` 在同一文档甚至同一页内混着三种来源，必须有
`source` 可信级字段。本 ADR 定协议身份、字段表、Rust 原生内核的物化口径、降级面、
MinerU 消费契约、向 myhloli 的回馈边界和迁移兼容。

## D1 协议身份：走 extensions 命名空间，schema_version 保持 2.0

**决策**：不抬 `docvortex.middle` 到 2.1。新增产品扩展键
`extensions.docvortex_typography`，自带 `version` 字段，协议身份与版本保持
`docvortex.middle` / `2.0` 不变。

```json
{
  "schema": "docvortex.middle",
  "schema_version": "2.0",
  "extensions": {
    "docvortex_typography": {
      "version": 1,
      "pages": [{"page_idx": 0, "runs": [ /* 见 D2 */ ]}]
    }
  }
}
```

理由（按权重排序）：

1. **既有先例就是这条路**。`extensions.docvortex_layout`（version 1，页几何）和
   MinerU 侧 `mineru_pdf_pages`（页级 PDF 原始事实，ADR-0042）都是"页面级/文档级原始
   事实住 extension、不进严格模型"的样板。`PageInfo` 是 `extra="forbid"` 严格模型、
   `TextSpan` 同样严格——协议演化的一贯做法就是新事实走 extension。
2. **2.1 的代价面太大**。抬版本要动：`schemas/middle-2.0.json` 再生成、所有严格读取
   器（DocVortex codec、HTTP/ZIP、Gradio 联合校验 schema+version）、Doclib 缓存比较
   （压缩要求来源/扩展/整本标识一致）、bundle 身份。而且字段挂哪儿是个假问题——
   `TextSpan` 不携带字体与几何是 2.0 的**明文契约**（current-medium.md），为字体开
   口子的同时还得决定字号是否进 Span 严格模型，牵一发动全身。
3. **向后兼容免费拿到**。读取从不丢弃未知应用扩展（JSON_PROTOCOL 明文），老消费者
   读不到 `docvortex_typography` 即忽略；新字段只出现在**新解析**结果里。
4. **merge 冲突面最小**。上游 myhloli 活跃，`docvortex.schema` 的 Pydantic 声明和
   schema 生成文件**一个字节都不改**；新增内容集中在一个新 extension 键和新 helper
   文件里。2.1 方案则要在上游自己的版本演化路径上抢号。
5. **DocVortex 侧机制现成**。`extensions` 本来就是 `dict[str, JsonValue]` + 轻量
   validator 钩子（`schema.py` 对 `docvortex_layout` 已有 `_normalize_layout_dimensions`
   先例），不需要新的严格类型。

**备选（否决）**：`docvortex.middle` 2.1+narrative，`TextSpan` 增加可选字体字段。
否决理由：收益只是类型化访问，代价是版本身份、严格读取器、Doclib 比较、schema 再生成
全链路改动；且字体信息本质是 run 级几何伴生数据，与"自然语言 InlineSpan 不携带字体"
的既有设计哲学相抵。若未来字体确需进 Span（如渲染器逐 Span 用字体），可在 extension
version 2 时再议。

## D2 字段表定稿：run 级六件套 + 逐字段 source

**run 的形成**：物化层把同一页内（字体、归一字号、weight 档位全同）的连续字符聚成
text run，每个 run 携带并集 tight bbox。公式、行内代码 Span 不进 run（非字体 run，
v1 范围外）。行内 `styles` 检测（stage17 的 `PDFTextStyleLine`）不变，typography 不
重复表达 bold/italic 语义标记，只表达**字体事实**。

### 载荷结构

`pages[].page_idx` 为**输出页索引**（0 基），与 `docvortex_layout`、`mineru_pdf_pages`
同口径（含页选择的原始索引语义）。bbox 为 0–1 归一化、top-left，与 Block bbox 同约定，
消费者按几何包含关系把 Block 关联到 run（探针口径：文本类块 text/title/header/table
在全部文本层文档 100% 命中，无需新字段做显式关联）。

### 六件套字段

| 字段 | 类型 | 取值域 / 约束 | 缺失语义 |
|------|------|--------------|----------|
| `font_family_raw` | `str \| null` | PDFium 原始字体名，**保留** `[A-Z0-9]{6}+` 子集前缀；溯源与复解析用 | 仅当名字整体不可解码且无替代时才 null |
| `font_family` | `str \| null` | 规范化 family：去子集前缀、可 UTF-8 解码（无 U+FFFD）。替代命中时填替代族名（如 `Droid Sans Fallback`），由 `source.family` 声明非原文 | 不可解码且无替代时 null；栅格页恒 null |
| `size_pt` | `float \| null` | 归一化字号，非 null 时恒 `> 1.0`；四舍五入到 0.1 pt（ties 向上，沿 `docvortex_layout` 尺寸取整先例）。**禁止透传 1.0 等未归一原始值** | 归一失败且 tight bbox 亦不可得时 null |
| `weight` | `int` | 档位枚举 `{0, 400, 500, 700}`：0=unknown、400=normal、500=medium、700=bold。**恒存在，用 0 表达未知**，不透传 425/455/480 等原始常量 | 无 null 态；档位映射见 D3.3 |
| `font_embedded` | `bool \| null` | 字体程序是否真实嵌入 PDF（判定取字体描述符，见 D3.2）。替代命中、无描述符程序流 → false | 不适用（栅格、Office 后置）时 null |
| `source` | `object` | 逐字段来源标记，键 `family`/`size`/`weight`，值取枚举全集：`pdf-native` / `droid-cjk-substitute` / `bbox-proxy` / `office-style` / `visual-proxy`。**字段非 null 必有对应 source 键** | 字段为 null 则该键不出现 |

`source` 枚举全集语义：

- `pdf-native`：PDFium 文本层直接可读（最高可信级）。
- `droid-cjk-substitute`：非嵌入 CJK 走了 droid-cjk-v1 替代；**替代命中 ≠ 原文真实字体**。
- `bbox-proxy`：size 由 tight bbox 高度回退推算（家族名等其他字段仍可为 pdf-native）。
- `office-style`：docx styles.xml / pptx theme 的样式与主题继承链（v2 后置，见 D4）。
- `visual-proxy`：栅格页视觉代理（OCR 行框反算 / 笔画密度分档），只贡献 size/weight。

**run 级可信级读法**：单 run 的综合置信度 = 各非 null 字段 source 的最低级；书级聚合
按字段级 source 分桶统计（"真实字体统计"与"替代/回退统计"分开）。

### 对探针报告 §6 的两处修订（已拍板确认）

1. 报告建议单一 `source` 枚举字段；本 ADR 改为**逐字段 source 对象**。理由：demo1 的
   典型形态是 family=pdf-native 而 size 全部 bbox-proxy，扁平单枚举会把整个 run 标成
   低可信级，聚合时把可用的 family 统计一起扔掉。
2. 报告建议 `weight: int` 自由档位；本 ADR 收紧为四值枚举，0 兼作 unknown 哨兵
   （与"weight 恒 0 不可用"的实测结论一致）。

## D3 三个工程点在 Rust 原生内核的物化位置与口径

三者的原料都已在原生内核（探针结论），全部属物化层工作，不改几何、不改
`NativeTextSnapshot` 的字符语义。

### 3.1 size：Tm/CTM 归一（新 PDFium 绑定）

- 现状：`rust/docvortex-pdfium` 尚无文本矩阵读取；extract 链路拿到的是未含 CTM/Tm
  缩放的原始字号。
- 新增：pdfium crate 增加逐字符文本矩阵读取绑定（PDFium `FPDFText_GetTextMatrix` 一类
  接口），物化层计算有效缩放：`size_pt = raw_size × |Tm scale|`。
- 回退：矩阵不可得或退化时，用 tight_bbox 高度回退（实测 100% 可得），该 run 标
  `source.size = bbox-proxy`。已知偏差：tight bbox 含上下延伸，行框略高于字号，
  v1 不加校正系数（校正在栅格视觉代理轮一并实测）。
- 物化位置：字符读取在 `src/docvortex/document/pdf/text/extract.py` 既有链路；
  归一计算放 Python 物化层（ARCHITECTURE 明文：numeric 进 core crate、传输在
  bindings、决策在 Python；本项属传输后物化，不进 core）。

### 3.2 family：规范化 + 嵌入判定 + 替代标注

- 规范化：去 `^[A-Z0-9]{6}+` 子集前缀；U+FFFD 检测（extract 已产出逐字符
  `font.name`，解码错误信息现成）。
- 嵌入判定：解析 `/FontDescriptor` 并检查 `/FontFile` / `/FontFile2` / `/FontFile3`
  程序流存在性（`classify.py`、`unicode_fallback.py` 已有描述符解析先例）。
  描述符缺失但字符集/编码可判定的按 false 处理并留诊断。
- 替代标注（新工程点）：`font_runtime` 的 droid-cjk-v1 回调目前只出委托诊断，需把
  "该字体请求被 Droid 接管"的命中标记 surfacing 到逐字体元数据，物化层据此写
  `source.family = droid-cjk-substitute`、`font_embedded = false`。

### 3.3 weight：档位映射表

逐字符 `weight` 原始值 → 档位（run 级取该 run 内众数，同 run 内应恒定）：

| 原始值 | 档位 | 说明 |
|--------|------|------|
| 700、900，或 flags 强制 bold 位 | 700 | demo2/page7/caibao1 等可判别场景 |
| 500 | 500 | |
| 400、300 及可判 regular | 400 | |
| 0、425、455、480 等常量，或 weight 缺失 | 0（unknown） | 文档级常量视同不可用（demo1 恒 0、中文论文恒 480、中文论文4 恒 455） |

映射表是纯物化层数据，放 Python 物化层常量；不进 core crate（无数值批量需求）。

### 3.4 输出钩子

仿 `extract_layout_geometry` / `attach_layout_image_rotations` 模式新增
`extract_typography(document, page_indices) -> dict`：在宿主关闭 PDFDocument 前复用
已有快照收集，产出 extension 字典；确定性后处理原样保留；MinerU 各 PDF 档位挂接
（与 `docvortex_layout` 同一挂接点）。

## D4 降级面

### 栅格页（source=visual-proxy）

- 页判定复用 `mineru_pdf_pages` 的 `text_layer_chars` / `raster_only` 页级事实
  （ADR-0042 通道）与探针 30 字符阈值口径；不新造判定信号。
- 只产出 size/weight 两个字段：size 来自 OCR/检测行框高度 × 72/DPI 反算（行框含延伸，
  系数待实测），weight 来自笔画宽度/前景密度分档（与文本层档位对齐）。
- `font_family_raw` / `font_family` 置 null，`font_embedded` 置 null，
  `source = {size: visual-proxy, weight: visual-proxy}`。
- 书级聚合时栅格页**只贡献字号/字重分布样本**；是否参与统计按"块内有无字体 run"
  判断而非块类型（探针观察：flash+txt 对纯栅格页仍产出大量 text 类型块）。

### Office 文档（office-style，v1 后置）

- 边界声明：**v1 只覆盖 PDF**。docx 字体在 styles.xml（74 处样式定义 + docDefaults
  继承）、pptx 在 theme（majorFont/minorFont），逐 run 可得性依赖继承链解析，
  探针实测逐 run 显式字体为 0%。
- 继承链解析落地时走 **extension version 1→2**（新增 `source=office-style` 的用法与
  文档级默认值），不新开键、不抬 middle 版本。
- v1 内 Office 结果不带 `docvortex_typography` 键（缺键 = 无数据，非空载荷）。

## D5 MinerU 侧消费契约

- **`mineru/types.py`**：v1 **不新增重导出**。extension 是 `JsonValue` 字典 + 校验
  函数，没有可重导出的 Pydantic 类型——沿 `mineru_pdf_pages` / `docvortex_layout`
  先例。若未来 DocVortex 在 `docvortex.schema` 加类型化模型，再按既有模式同步重导出。
- **校验**：MinerU 新增 `validate_typography`，只在键存在时校验
  `version == 1`、`page_idx` 唯一且为输出页索引子集、source 枚举成员、weight 档位
  成员、size_pt > 1.0 守卫；随 `validate_mineru_metadata` 一起跑（envelope 明文：
  MinerU 只校验已存在的自身/产品扩展）。DocVortex 不依赖该枚举，完整保留。
- **layout_quality 聚合接入点**：`mineru/parser/jobs_outputs.py` 的
  `compute_layout_quality()` → `scripts/layout_quality/service.py` 的
  `analyze_parse_result()` 增加 typography 维度：家族多样性、嵌入率、替代命中率、
  正文基准字号一致性（size_pt 分布主峰）。书级风格档案字段并入其 dict 输出，
  `OutputFiles.layout_quality` 产物结构不变。
- **书级风格档案数据流**：DocVortex 逐页 runs（middle.json extension）→ MinerU 聚合
  （按字段级 source 分桶：真实统计 / 替代统计 / 代理统计；栅格页只入 size/weight）→
  layout_quality 派生产物。**MiddleJson 的 Block/Span 不变**，聚合是纯下游派生。

## D6 合流策略（向 myhloli 回馈）

- **可提案上游**（协议中立、无 MinerU/Droid 语义）：extension 机制与载荷骨架、
  逐字段 source 形状、size Tm 归一工程点、family 规范化、weight 档位映射表。
  上游提案用 source 枚举子集 `{pdf-native, bbox-proxy, office-style, visual-proxy}`。
- **留 fork**：`droid-cjk-substitute` 枚举值及替代命中 surfacing（上游无 Droid 策略）、
  栅格 visual-proxy 通道（OCR 管线在 MinerU 侧）、MinerU 消费契约（校验、
  layout_quality、书级档案）。
- **冲突面**：提案路径不触碰上游 Pydantic 声明与 schema 生成文件；fork 独有语义
  集中在 `font_runtime` 标注与新 helper，上游同步（ADR-0039 流程）时无声明冲突。
- **发布**：DocVortex 下一个 `+narrative` wheel 携带（ADR-0040 标注不变），MinerU
  钉版通道现成（`pyproject.toml` 的 Release wheel 直引 + 硬钉版）。

## D7 迁移与兼容

- 既有 2.0 结果**不改写**：`docvortex_typography` 只出现在新解析产物。
- 老消费者读不到键即忽略；读取从不丢弃未知扩展；bundle 2.0、Doclib 历史缓存兼容
  （3.4.5 / 旧 MinerU 2.0）不受影响——带 typography 的新缓存与旧缓存因 extensions
  不比较一致，天然不合并压缩，无需特判。
- 三平台几何比较（`compare_font_platforms.py`）不受影响：typography 复用既有 tight
  bbox，不改字符几何。
- 性能：新增的是物化层逐字符读取（已有批处理链路）+ 一次逐字符文本矩阵读取绑定，
  不进五次热运行验收之外的路径；验收时按 stage 报告惯例单列分账。

## 后果

- middle 协议在**零版本变动**下获得排版事实层；渲染器与书级档案有统一的字体可信级
  数据源。
- 字段表比探针报告多一处结构修订（逐字段 source），消费者聚合逻辑稍复杂但统计不再
  被最弱字段拖垮。
- MinerU 侧新增一个校验器与 layout_quality 维度；DocVortex 侧新增 extract 钩子、
  文本矩阵绑定与替代标注 surfacing。

## 拍板记录（2026-12-13，主人审毕）

四个决策点全部按草案/推荐通过；其余审读点按草案默认：

1. **D1 路线**：按推荐——extensions 命名空间 `docvortex_typography` v1，
   `docvortex.middle` 保持 2.0，不抬 2.1。
2. **D2 source 形状**：按推荐——逐字段 source 对象（对 REPORT §6 的修订 1 成立）；
   键名 `docvortex_typography` 按草案默认。
3. **D2 weight 档位域**：按推荐——`{0,400,500,700}`，0 兼作 unknown 哨兵；
   **500 档保留**。
4. **版本号**：定为 **0.9**（0.9+narrative）。

默认通过项：size 取整 0.1 pt、D6 回馈切分（source 枚举子集提案 myhloli、
MinerU 消费面与 droid 语义留 fork）。

## 未决事项（不阻塞 v1 落地）

- 混合扫描+文本层书籍样本复测（探针遗留）。
- 栅格视觉代理精度实测（本轮只列清单与降级契约）。
- Office 继承链解析与 extension v2。
- 公式/代码 Span 的字体覆盖（v1 明确范围外）。