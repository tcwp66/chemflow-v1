# Chem Literature Workflow — 项目续开发上下文

更新时间：2026-07-24；代码基线：`dab1346`。工作区已有约 80 个未提交的在研改动，**不得通过 reset/checkout 清除**。

## 1. 项目目标

把化学论文 PDF 转为可审计的标准化反应数据：先构建并验证 `Reaction Graph`，再导出 AHO CSV。核心是图文证据、结构识别、化学验证和人工/AI 复核均可追溯；AI 不调度流程。AI 可在两类哈希绑定合同中产生 SMILES：MolScribe 失败后的 Generator 候选，以及 Universal Reviewer `REPAIR` 的单一修复候选。它只能展开源图中可见、且列在版本化 proposal registry 的固定缩写（例如 `Ph`、`BF4`），不能补全任意 `R`/`Ar` 或未知缩写。所有 AI 候选都必须重新经过 RDKit、回绘、独立盲审和立体证据门禁。

## 2. 当前目录结构

```text
chem-literature-workflow/
├─ config/                 # 模型、阈值、缓存、冻结 Schema、放行策略
├─ knowledge_base/         # 配体/催化剂等受控知识库（待扩充）
├─ src/chem_workflow/
│  ├─ schemas/             # JSON Schema 与 artifact envelope
│  ├─ modules/             # 各独立解析、验证、图构建、导出模块
│  ├─ orchestration/       # 固定 Pipeline、依赖图、checkpoint、manifest
│  ├─ interfaces/, statuses/, mocks/, logging/
│  └─ cli.py
├─ tests/{unit,contracts,integration,end_to_end}/
├─ tests/fixtures/         # 含 Guan 芳香性回归 fixture
├─ tools/                  # 本地模型 worker / RDKit 工具脚本
├─ runs/                   # 运行产物与 checkpoint（不作为源码）
└─ pyproject.toml
```

## 3. 已完成的功能

- Schema-first 模块化骨架、固定依赖顺序、失败/依赖阻断、日志、manifest、断点缓存与 mock E2E。
- MinerU 适配：限定页数、标准化 `document_layout.json`、页面渲染、bbox/图注/阅读顺序、原始输出与来源哈希保留。
- 文本语义：规则优先的化合物标签、反应关系、条件/单位、词典角色分类、OpenChemIE 候选边界、字段级 provenance。
- 图像拓扑/图文映射、DECIMER segmentation + crop QC、Symbol Observation/Definition（`*`、Ar/R 等不直接改 SMILES）。
- OCSR 调度已切到默认 `single_primary_with_escalation`：MolScribe → RDKit → 盲视觉审核；DECIMER Transformer 仅高风险升级，严格双模型仍可配置。
- RDKit 验证、候选仲裁、独立视觉审核；已修复“六元环 + Br 即误判芳香”的审核逻辑，芳香性与骨架/键级独立审计。
- `StereoEvidenceResolver` 已接入：最小文本/SI/图像证据检索、编号绑定、RDKit CIP/E/Z 审计；手性未确认不会放行 isomeric SMILES。
- Scope 图语义（仅 V2）：正文/表格/图题图注的显式反应语义优先；物理箭头只记录支持、直接冲突或不可用。OCR 编号保留为审计观察，不能否定已引用的语义关系；仍保留模板角色、系列配对、`ScopeSeriesExpander`、`reaction_instances` 与 delivery/audit CSV 骨架。
- 单独反应语义场景（V2）：无可复用模板时，`TEXT_CONFIRMED` 的正文/表格/图题图注反应事件可先确定反应物/产物角色；同一被明确引用 Figure/Scheme 中的唯一已确认标签绑定只定位对应结构。物理箭头仅作为诊断性支持/冲突/不可用证据，既不创建角色，也不阻断语义场景。缺少唯一图文绑定、结构、视觉/手性或 RDKit 证据时仍按原门禁进入 review，禁止正式 CSV。
- Reaction Scene 分流（V2）：`reaction_scene` 将正文、表格和图题/图注语义写成共享的、哈希绑定的视觉路由。只有 `REACTION_SCENE` 与 `SCOPE_SCENE` 可进入 segmentation/crop QC/OCSR；机理、DFT/催化循环、晶体/XRD 和无语义锚点图块被保留为审计证据但不调用 OCSR。Scope 场景中的 `*`/dummy OCSR 结果归为非确定模板，保留原始候选而不要求 AI 补图。
- 模型反应与条件筛选语义（V2）：当正文先明确模型事件（如 `1a + 2a → 3a`），再以文字说明 `2b/2c/2e/2f` 等试剂变体的抑制、相近反应性或选择性变化时，语义层发布非放行的 `reaction_families` 与 `screening_reaction_variants`。变体继承的是“模型目标”而非已观察到的产物；未被正文唯一编号的描述（如仅写 PF6 阴离子）必须保留为标签待绑定，不能猜测图中编号。该路径只使用正文/表格/图题图注证据，不依赖箭头方向或空间邻近。
- Reaction Graph 与 AHO 20 物理列 CSV/provenance/export report 的确定性导出与契约测试；列顺序冻结于 `config/output_schema.yaml`，无隐式序号列。
- `CODEX_DIRECT_DELIVERY` 已支持版本化 `condition_details`：正文图注、表格脚注、共享条件、SI 通法和单条实验可按字段分层合并；投料、当量、催化剂/配体、溶剂体积、温度、时间、气氛及后处理分别保留值、状态和来源。缺失字段标记 `NOT_FOUND` 但不删除非正式行，主文/SI 冲突保留为多个 observation，禁止静默选值。
- 条件补齐现使用通用 `condition-observations-import -> condition-structure`：Codex 只需提交带显式适用范围的来源观察清单，程序负责 PDF/记录哈希绑定、批量继承、脚注子集、冲突、优化记录和字段级 provenance；禁止再写论文专用条件补齐脚本。编译结果仅能作为非正式条件/结果元数据注入，不能改写结构、手性或放行状态。
- 测试环境已修复：固定解释器 `D:\ai4s\rdkit-demo-env\python.exe` 已装 `PyMuPDF 1.28.0`；`pytest -q` 和 `git diff --check` 最近均通过。

## 4. 正在开发的功能

- 使用 Guan 2024 Scheme 1 做真实模型分阶段验证：先全图 29 个对象/27 个产品标签，再验证模板 1、模板 2、2a，随后 2l/2o/2z/2aa，最后全部 27 个实例。
- 完成真实 DECIMER Image Transformer 常驻执行器、权重预检与双候选升级路径；当前默认不在低风险对象启动它。
- 将已实现的 Scope 批处理真正跑到“已验证产品 → 受控 C–OH→C=O 逆变换 → 反应实例 → delivery CSV”闭环。未验证结构仍只能进 audit CSV。
- V2 `ScopeSemanticResolver` 已改为语义优先：唯一的、带 provenance 的正文/表格/图题图注模板可以在无可靠箭头时建立非放行的 Scope membership；同图多语义模板仍须复核，绝不由箭头或空间邻近猜选。
- 针对 Guan `2a` 和后续实例继续检索 SI/正文中的明确手性证据；没有唯一证据必须维持阻断。
- 外部审核回执使用 `review-resume-status` 统一检查：只有每个导出的 AI proposal / blind visual review request 都有一份 hash-bound accepted receipt 后，才报告 `READY_FOR_FORMAL_DOWNSTREAM_RESUME`；该检查本身不运行 Graph 或 CSV。

## 5. 关键技术

- Python 3.11+；JSON Schema；Pydantic 未作为主契约层；原子写入 + fingerprint checkpoint。
- MinerU 仅做文档空间解析；OpenChemIE 仅作文本/拓扑候选；DECIMER Segmentation 仅做实例裁剪；MolScribe/DECIMER Transformer 仅产出候选；RDKit 负责规范化、sanitize、图比较、CIP。
- `artifact envelope` 是正式缓存唯一来源，必须含 schema/version、producer、run/input/config/model hashes、状态、payload、provenance、warnings/errors/metrics；公开 JSON 只是其投影。
- 视觉审核采用原图优先、再对照 RDKit 回绘的盲审；与结构编号唯一绑定的正文、表格、图注和 SI 原文作为只读交叉证据，用于发现环大小、链长、取代位点、酯基或立体化学矛盾。Universal Reviewer 可在 `REPAIR` 中给出一个修复后 SMILES，并对分子式/HRMS、系统名称、保护基生命周期、手性和跨页面身份作结构化判定；程序负责验证合同、重跑全部结构检查并决定状态。
- Reviewer 分发使用 canonical request 与 ASCII-safe dispatch request 的双哈希绑定。程序在启动
  AI 前一次性验证 UTF-8、合同、盲化字段、文件存在性与图像哈希，并将源图和回绘复制到
  content-addressed ASCII 路径。独立 Reviewer 使用滑动并发窗口，每个上下文只处理一个结构。

## 6. 重要文件说明

| 文件/目录 | 用途 |
| --- | --- |
| `config/schema_freeze.yaml` | 冻结版本 `2.0.0`、拒绝未知字段、artifact 清单 |
| `config/release_policy.yaml` | 唯一集中放行规则；当前 `strict_stereo` |
| `config/ocsr.yaml` | 默认单 MolScribe + 风险升级 DECIMER 的调度 |
| `src/chem_workflow/orchestration/dependency_graph.py` | 固定阶段及依赖关系 |
| `src/chem_workflow/modules/document_parser/` | MinerU、页面渲染、布局可视化 |
| `src/chem_workflow/modules/ocsr/` | 模型适配器、候选生成与 checkpoint |
| `src/chem_workflow/modules/visual_reviewer/` | RDKit 回绘/盲审包、芳香性审核维度 |
| `src/chem_workflow/modules/stereo_evidence/` | 通用手性证据检索、绑定、CIP 审计 |
| `src/chem_workflow/modules/{scope_semantic_resolver,scope_series_expander,scope_reaction_instances,scope_csv_exporter}/` | Scope 系列语义与批量实例/CSV |
| `tests/fixtures/visual_review/guan_scheme1_2a_aromaticity_regression.json` | 芳香/非芳香环误判的永久回归案例 |
| `tools/local_*_worker.py` | 本地模型常驻 worker，勿在模块中复制模型调用逻辑 |

## 7. 已知问题

- Guan 真实链路尚未完成结构级放行：标签与 Scope 图语义已正确，产品 SMILES、模板一致性、受控逆变换及手性证据仍需真实模型验证。
- DECIMER Transformer 权重虽已下载，但执行器/真实推理 smoke 未完成；不可用时必须 `SECONDARY_MODEL_UNAVAILABLE → HUMAN_REVIEW_REQUIRED`，不能降级放行。
- OpenChemIE ChemRxnExtractor 曾有本地 `IndexError`，runner 必须返回 `MODEL_INFERENCE_FAILED` 并让规则主线继续；ChemNER 权重已在本地但需在同一运行环境 smoke。
- OCR 的标签批处理需使用常驻 worker；禁止每个 ROI 启动一个进程。`21→2l`、`20→2o` 仅能在字形、空间和唯一编号序列共同支持时规范化。
- `knowledge_base/` 仍需补足、版本化常见配体/催化剂/溶剂/添加剂的证据库，不能在导出时从名称临时推结构。

## 8. 建议下一步

1. 对 Guan Scheme 1 执行 29 对象/27 标签的真实批量 OCR checkpoint，产出并校验 envelope。
2. 配置并 smoke `DecimerTransformerBackend`（模板 1、模板 2、2a）；确认真实加载次数、权重 SHA256、输出与耗时。
3. 用一个干净 2a 实例走 MolScribe → RDKit → 盲视觉 → StereoEvidence；若高风险则升级第二模型，否则安全阻断。
4. 仅对验证通过的产品执行受控 RDKit `C–OH → C=O` 逆变换，构建独立 `reaction_instances`；单实例失败不影响其他实例。
5. 运行 Scope delivery/audit CSV，确保 delivery 无未验证 SMILES、隐含编号或 review 对象；最后再扩大到 27 个实例。

## 9. Codex 直接交付的通用用户授权

用户已明确授权后续文献使用 `CODEX_DIRECT_DELIVERY`，不再需要预先为每个 PDF 的
SHA-256 创建单篇白名单项。每次直接交付仍必须将决策输入与实际 PDF 的 SHA-256 精确
匹配，并保留输入 PDF/图像、MolScribe 原始候选、修复前后 SMILES、理由、来源哈希和
Codex 审核结论。直接交付的结构审核必须另行保留源图到 RDKit 回绘图的盲审比较、独立转录的
Reactant/Product 分子图、取代位点观察、RDKit CIP 结果和逐状态结论；SMILES 可解析或重原子
守恒本身不得作为结构正确性的证明。

该模式只能输出 `delivery_mode=CODEX_DIRECT_DELIVERY`、`formal_release=false` 的
非正式 CSV；不可伪装成 `READY_FOR_EXPORT`、Reaction Graph 放行或 AHO 正式交付。
正式工作流的证据、人工复核和所有 release gates 不因该授权而改变。

直接交付同时支持两种决策契约：`v4` 为完整源图—回绘审计，结构字段必须全部通过；
`v5` 为交付优先的字段级证据模式。`v5` 对正文、图注或 SI 已确认的反应事件保留一行，
仅填写已有证据的 SMILES、产率、选择性和条件，未证实字段必须留空并在 JSONL 中记录
`PARTIAL_EVIDENCE`、八项审核状态和未解决原因。它绝不允许用空值作为生成或猜测结构的理由。

## 10. 不可改动 / 注意约束

- 缺少唯一化合物标签、系统名称、分子式/HRMS、保护基、手性或跨页身份等结构化证据时，不得直接复用历史 Codex 判断，也不得把候选 SMILES 暴露给证据检索阶段。先运行 source-only `SourceEvidenceRecovery`：只读取哈希绑定的原始裁图、主文和 SI，逐项返回 `FOUND`、`SOURCE_CONFLICT`、`NOT_FOUND` 或 `SOURCE_UNREADABLE` 以及精确页码/摘录。当前请求哈希绑定的回执导入后，必须重新运行程序检查，再生成新的独立 Universal Reviewer 请求。历史或迁移后的决策只能作为候选来源 provenance，不能算作本轮源码对比或本轮 Reviewer。

- 模块只能通过公开 Schema/JSON/envelope 传递；不依赖全局变量、隐藏临时文件或读取 MinerU 私有输出。
- 不修改已确定上游产物；不得把 mock、fixture、历史 checkpoint 当真实推理；输入/配置/模型哈希变更必须失效下游缓存。
- 禁止 AI 直接写 `release_to_graph` / `READY_FOR_EXPORT`，也禁止按化学常识把 Ar 写成 Ph、`*` 写成 `[*]`。真实 OCSR 失败时 Generator 可给出一至三个 raw SMILES；Universal Reviewer `REPAIR` 可给出一个修复后 SMILES。二者都只可按请求附带、哈希记录的固定缩写表展开源图中可见的具体缩写，不能扩展未知缩写或 Markush；都不是放行结果，必须通过 RDKit、回绘、独立盲审和严格立体证据。
- 未通过 crop QC、未定义 Markush/开放片段、标签绑定歧义、结构/视觉/手性证据不足、或 Graph 非 `READY_FOR_EXPORT` 时，必须阻断正式 CSV。
- 连接关系通过而手性未确认：仅可保留 connectivity-only 节点（受数据集策略限制），不得输出未确认的 isomeric SMILES。
- Scope 只按相同后缀生成 `1x→2x`，标为 `SERIES_TEMPLATE_INFERRED_PAIR`，不能冒充显式关系或交叉配对。
- 真实运行从小样本开始；不得整篇 PDF、整张 Scheme 或全 27 实例无门禁地并发运行。
- 保留原始图、mask、context crop、模型原始输出、坐标和字段级 provenance；删改前先确认目标，禁止 `git reset --hard` / `git checkout --`。

### 无打印编号的结构身份

- Scheme 或衍生化路线没有给结构打印化合物编号时，不得把 `Me`、`Ph`、`OMe` 等结构内部缩写提升为 `compound_label`，也不得要求 Source Evidence Recovery 发明编号。
- 对已唯一对齐的结构，使用 `EVENT_ROLE_COORDINATE`；共用中间体不能唯一归属一个箭头时，使用 `FIGURE_OBJECT_COORDINATE`。两者都必须绑定结构/segment ID、图中对象或坐标以及当前裁图 SHA-256。
- 此时 `label_binding_status=LABEL_NOT_APPLICABLE`。该状态只替代“必须存在打印编号”的请求门禁，不替代 Crop QC、RDKit、回绘、语义、手性、反应拓扑、Universal Reviewer、provenance 或正式放行门禁。

## 快速命令

```powershell
$env:PYTHONPATH = 'src'
& 'D:\ai4s\rdkit-demo-env\python.exe' -m pytest -q
& 'D:\ai4s\rdkit-demo-env\python.exe' -m chem_workflow preflight --config config/default.yaml --input <run-input>
git diff --check
```

若重建测试环境：

```powershell
& 'D:\ai4s\rdkit-demo-env\python.exe' -m pip install '.[dev,pdf-render]'
```
