# MetaMate · 系统评价与 Meta 分析工作台

一个面向循证医学研究的本地工作台：从检索、去重、筛选、数据提取，到统计合成、
偏倚风险评价、GRADE 分级与 PRISMA 报告导出，全流程在一个界面内完成。
所有统计计算在本机进行，不依赖 R 或 scipy 即可出结果，同时提供可复现的 R 脚本。

```bash
pip install -r requirements.txt
streamlit run app.py
```

---

## 一、支持的分析形式

| 分析形式 | 效应量 / 方法 | 典型场景 |
| --- | --- | --- |
| 干预性 · 二分类 | OR / RR / RD；零事件连续性校正 | RCT、队列比较干预效果 |
| 干预性 · 连续型 | MD / SMD（Hedges g，含小样本校正） | 量表评分、实验室指标 |
| 单组率 | logit / Freeman-Tukey 双反正弦 / 原始比例 | 患病率、单臂试验缓解率 |
| 相关系数 | Fisher z | 关联强度、心理测量 |
| 生存分析 | HR（由 HR+CI 直接取，或由 log-rank P 反推） | 肿瘤、心血管结局 |
| 剂量反应 | 两步法（研究内加权回归 + 研究间随机效应） | 营养、药物剂量梯度 |
| 诊断准确性 | Reitsma 双变量随机效应模型，含 SROC 与 AUC | 诊断试验、筛查工具 |
| 网状（间接） | Bucher 法 + 直接/间接一致性 Z 检验 | 无头对头证据 |
| 通用 | 任意 TE + seTE | 已有换算结果的场景 |

## 二、统计方法清单

**合并与异质性**

- τ² 估计器：DL、REML、PM（Paule-Mandel）、HS、SJ、HE，可一键做多方法对照
- 随机效应 / 固定效应；Hartung-Knapp-Sidik-Jonkman 校正 + Röver 方差调整
- Cochran Q、I²（含置信区间）、H²、τ²
- 95% 预测区间（按 Cochrane 推荐使用 t_{k-2}）

**稳健性**

- 留一法（leave-one-out）
- 累积 Meta 分析（可按年份排序）
- 亚组分析（组内合并 + Q_between 组间检验）
- 加权最小二乘 Meta 回归（残差法 τ²、HKSJ 稳健方差、R²）

**发表偏倚**

- Egger 回归检验
- Begg 秩相关检验（Kendall τ）
- Harbord 检验（二分类数据专用）
- Duval-Tweedie trim-and-fill（自动判定截断侧）
- PET-PEESE
- Rosenthal 失安全数

**偏倚风险与证据分级**

- RoB 2（5 领域 + 官方汇总算法）
- ROBINS-I（7 领域 + 取最严汇总）
- Newcastle-Ottawa Scale（9 星）
- QUADAS-2（4 领域）
- AMSTAR 2（16 条目 + 可信度分级）
- GRADE：五降级域 + 三升级项，并可由当前统计结果自动给出降级建议（人工可改）

## 三、外部文献批量导入

除在线检索 PubMed，还可以把其他数据库导出的文献一次性批量导入，与检索结果合并去重后
一起交给 AI 预筛。**格式自动识别**，不需要手动选择。

| 格式 | 来源 | 含摘要 |
| --- | --- | --- |
| **RefWorks** | 知网 CNKI、万方、维普（**推荐中文库用这个**） | 是 |
| RIS | EndNote、Web of Science、Embase、Cochrane、Scopus | 是 |
| NBIB / MEDLINE | PubMed 原生导出 | 是 |
| EndNote (.enw) | EndNote 桌面版 | 是 |
| BibTeX | WoS、Scopus、Google Scholar | 视导出设置 |
| CSL-JSON | Zotero、Mendeley | 是 |
| 知网表格 | 知网「导出文献」复制版 | **否**（会明确提示） |

实现要点：

- **编码自适应**：中文库导出常见 UTF-8 / GBK / GB18030，逐级回退尝试，不乱码
- **跨行摘要**：RefWorks 与 EndNote 的摘要常被硬换行拆断，按「行首是否为新标签」重组
- **中文作者拆分**：区分中文「王伟，李娜」与英文「Smith, John A.」两种分隔习惯
- **不臆造数据**：缺摘要、缺 DOI 会如实提示（这正是知网表格格式的固有限制），不填充推测值
- 多文件可混合格式一次上传，也可直接粘贴文本

> 提示：知网表格导出默认**不带摘要**，AI 只能凭题名判断。要发挥 AI 筛选能力，
> 务必选 **RefWorks** 格式导出。

## 四、全文获取（并入「外部文献导入」）

**PDF 与 CAJ 和其他题录文件在同一个入口导入**——第 2 步「外部文献导入」下有三个页签：题录文件 / 全文 PDF·CAJ / 自主搜寻。这样导入材料时不用在不同步骤间来回切换。

摘要的信息量有限，很多研究设计与结局细节只在全文里。全文获取有两种方式：

**自主搜寻（开放获取）**

按 DOI / PMID / PMCID 依次查询 **PMC 全文 XML → Europe PMC → Unpaywall → Semantic Scholar → 预印本平台**，自动下载并把 PDF 解析成正文。

- 只取**合法的开放获取副本**，不绕过付费墙、不模拟登录、不抓取需要订阅授权的资源
- 拿到的 PMC XML 直接是纯文本，质量最高；PDF 则走下面的解析器
- 每个来源的尝试结果都会列出来（成功/失败原因），不隐瞒失败
- 抓取做安全校验：拒绝内网地址与云元数据服务，防止 SSRF

**上传解析**

| 格式 | 解析方式 | 说明 |
| --- | --- | --- |
| **PDF** | pdfplumber 优先，pypdf 回退 | 扫描版会明确提示需要 OCR，不假装成功 |
| **CAJ** | 内嵌 PDF 提取 → 文本片段扫描 → zlib 解压扫描 | 知网私有格式，尽力提取并如实报告完整度 |

CAJ 几点实情：

- CAJ 是知网私有加密容器，**没有公开规范**，纯 Python 无法保证完整解析
- 若 CAJ 内部嵌的是 PDF（部分版本如此），可以完整提取，正文质量等同 PDF
- 只能提取到文字片段时会明确标注「可能不完整」
- 都失败时会告诉你用 **CAJViewer 另存为 PDF** 再上传——这是最可靠的做法

解析时做了这些处理：中文/英文断行重组、编码自适应（UTF-8/GBK）、
去乱码校验（用常用字比例判断编码是否解错）。

**全文的作用**：进入筛选步骤后，有全文的文献会自动用全文片段判断纳排，
其余用摘要。AI 提示词里也明确要求依据全文的研究设计与结局判断。

## 五、多人并行使用与数据隔离

平台本身就是多用户架构，下面这些是刻意为并行使用做的处理：

**隔离机制**

1. **会话数据**：检索记录、筛选结果、分析数据存在各自浏览器的会话里，互相不可见，会话结束即释放
2. **临时文件**：所有落盘产物写入按会话 ID 隔离的独立目录，两个用户同时点「生成 R 脚本」不会互相覆盖（v1 会覆盖，因为路径写死为 `meta_project/`）
3. **解析缓存**：以「文件内容哈希」为键，不同人上传同名但内容不同的文件不会命中同一份缓存
4. **无全局可变状态**：移除了会跨会话串写的模块级变量（如进度提示）
5. **自动清理**：只清理超过 12 小时未活动的目录，不动活跃会话

**进度保存**

会话数据随页面关闭释放（这是隐私与隔离的代价），所以提供三种留存方式：

| 方式 | 操作成本 | 适用场景 | 容量 |
| --- | --- | --- | --- |
| **浏览器自动保存** | 点一次按钮 | 同一台电脑同一浏览器，下次打开自动提示 | 约 4MB，超大项目自动精简 |
| **项目码** | 复制粘贴一段文字 | 任意设备、清理浏览器后恢复 | 同上，`MM1-` 开头的短码 |
| **ZIP 存档** | 下载文件 | 长期归档、交给合作者 | 无限制，含全部 CSV |

实现要点：

- 项目码 = `MM1-` + zlib 压缩后的 urlsafe Base64，实测 68KB 数据压到 1.6KB
- **体积自适应**：超过浏览器上限时按「操作日志 → 检索摘要 → 诊断数据 → 筛选摘要 → 仅保留决策」
  逐级精简，每次都明确告知裁掉了什么，绝不静默丢数据
- 新会话打开时若为空项目，页面顶部主动提示「接着上次做？」并给出粘贴框
- 三级方案都只在本机与用户浏览器之间流转，**服务器不保存任何用户项目**
- 项目码含题录与筛选记录，界面会提示不要公开发送

## 六、报告合规

- **PRISMA 2020 流程图**：SVG 矢量输出，可直接插入论文，计数规则闭合（去重后 = 纳入 + 排除 + 待定）
- **PRISMA-S 检索留痕**：记录每个数据库的检索式、日期、命中数与去重明细
- **PRISMA 2020 条目自检**：24 项规则化检查，标出仍缺失的条目
- **方法学与结果段落草稿**：按实际统计结果自动成文，数字全部来自计算而非模型生成
- **完整 HTML 报告**：自包含单文件，图表内嵌，可直接打印或转 PDF
- **R 复现脚本**：与界面设置一一对应（metafor 主、meta 交叉验证）

## 七、AI 的使用边界

这一层是刻意收窄的，因为循证医学对可追溯性的要求高于自动化程度：

1. **不作为决策主体**。Cochrane 要求筛选由至少两名人类评价者独立完成，AI 只做三分类预筛与优先级排序，全部判断需人工复核。
2. **不生成数字**。效应量、样本量、事件数一律由本地算法计算或人工录入。涉及数值的环节只做逻辑一致性检查（如效应量是否落在 CI 内、事件数是否超过样本量），不允许模型补全。
3. **可量化可靠性**。提供双次独立调用的 Cohen's κ 检验，用一致性数据说明"AI 预筛能否真的省时间"。
4. **可留痕**。记录模型名、提示词版本与每条的判断依据。

## 八、项目结构

```
app.py                      Streamlit 主界面（8 个步骤）
metamate/
  stats.py                  统计引擎：分布函数、τ² 估计、合并、敏感性、偏倚检验
  effects.py                效应量换算：二分类/连续/单组率/相关/HR/剂量反应/诊断双变量
  quality.py                RoB 2、ROBINS-I、NOS、QUADAS-2、AMSTAR 2、GRADE
  figures.py                SVG 图表（森林图、漏斗图、PRISMA、交通灯）与报告文本
  searching.py              PubMed / Europe PMC 检索、去重、PRISMA-S 留痕
  importers.py              多格式导入：RefWorks/RIS/EndNote/NBIB/BibTeX/CSL-JSON/知网表格
  workspace.py              会话隔离、私有工作区、项目存档与打包导出
  fulltext.py               全文解析：PDF（pdfplumber/pypdf 双层）与 CAJ（内嵌PDF/文本/zlib）
  fulltext_search.py        自主搜寻开放获取全文：PMC / Europe PMC / Unpaywall / SS / 预印本
  aiassist.py               AI 拆题、预筛、一致性检验、PRISMA 自检
  xlsx.py                   零依赖 xlsx 导出（无 openpyxl 时自动回落）
methodology_literature.csv  方法学文献索引（PubMed 检索所得元数据）
app_v1_backup.py            改造前的旧版本，可回退
```

步骤顺序：① 检索与去重 → ② 外部文献导入（题录 + 全文）→ ③ 文献筛选 →
④ 数据与效应量 → ⑤ 统计合成 → ⑥ 偏倚与 GRADE → ⑦ 报告与存档 → ⑧ 方法学参考

## 九、数值校验

统计引擎以公开基准做过核对，而非仅凭"能跑通"：

- 分布函数（正态 / t / χ² 分位数与尾概率）对查表值，误差 < 1e-5
- metafor 官方 `dat.bcg` 数据集（13 项 BCG 试验）：REML 的 τ² = 0.3132、I² = 92.1%，与官方示例一致
- Egger 检验在 BCG 数据上 t = −2.27、P = 0.044，方向与 R `meta::metabias` 一致
- 双变量诊断模型：高判别力数据 AUC ≈ 0.93，无判别力数据 AUC = 0.5

## 十、方法学依据（节选）

- Page MJ, et al. The PRISMA 2020 statement. *BMJ* 2021;372:n71.
- Higgins JPT, et al. *Cochrane Handbook for Systematic Reviews of Interventions*, v6.
- Viechtbauer W. Conducting meta-analyses in R with the metafor package. *J Stat Softw* 2010.
- IntHout J, et al. The Hartung-Knapp-Sidik-Jonkman method. *BMC Med Res Methodol* 2014.
- Riley RD, et al. Prediction intervals for random-effects meta-analysis. *Stat Med*.
- Reitsma JB, et al. Bivariate analysis of sensitivity and specificity. *J Clin Epidemiol* 2005.
- Sterne JAC, et al. RoB 2: a revised tool for assessing risk of bias in randomised trials. *BMJ* 2019.
- Sterne JAC, et al. ROBINS-I. *BMJ* 2016.
- Guyatt GH, et al. GRADE guidelines.
- Rethlefsen ML, et al. PRISMA-S. *Syst Rev* 2021.

完整索引见 `methodology_literature.csv`（299 条，含 DOI 与 PMID，可在「⑧ 方法学参考」步查阅）。

## 十一、已知边界

- 网状 Meta 仅实现 Bucher 间接比较与一致性检验；完整的贝叶斯网状模型需在 R（gemtc / netmeta）中完成。
- 剂量反应实现线性的两步法；非线性（限制性立方样条）需用 R `dosresmeta`。
- 单臂率的 Freeman-Tukey 转换回原尺度为近似还原，报告时须注明。
- GRADE 的间接性与升级项需人工判断，自动建议不能替代研究团队决策。