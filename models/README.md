# 训练好的链路风险预测器

## 12 月 13 日正式实验

[候选配置](field_1213/candidate.json)指向同目录的全量训练模型，阈值为 0.45。拉取仓库后，按[现场手册](../docs/A-1213.md)准备环境，在仓库根目录运行以下命令。

```powershell
python scripts/field.py check --candidate models/field_1213/candidate.json --frozen
```

## 12 月 5 日历史模型

本目录顶层的 `model.joblib` 和评估结果保留供历史复现。原始文件是 `ml/artifacts/trace/` 的副本（该目录被 .gitignore 忽略）。

> **历史包**　旧脚本逐折保存，最后一折会覆盖之前的模型。当前现场使用 `scripts/prepare_field.py` 另行生成的全量候选包及其 candidate.json，见[操作手册](../docs/A-1213.md)。下文指标仅指旧版。不要将旧包与新版特征直接用于正式对照。

## 1. 这是什么

以过去 2 s 的 13 维链路特征（`ml/build_dataset.py` 口径）预测未来 1 s 内链路是否恶化（RTT P95 ≥ 80 ms 或丢包率 ≥ 3%）的二分类模型。

| 文件 | 内容 |
|---|---|
| `model.joblib` | 模型包（`joblib.load` 得到一个 dict）：`model`（HistGradientBoostingClassifier 主模型）、`features`（13 个特征名，即输入顺序）、`window_s / horizon_s / step_s`（2 / 1 / 0.2 s）、`impute_median`（NaN 填充中位数）、`rtt_thresh / loss_thresh`（80 ms / 3%）、`threshold`（0.339，训练集上 F1 最优的判定阈值；**调度器运行时不用它，用 0.50**，见 `docs/04-预测器.md` 第 10 节） |
| `metrics.json` | 留一 trace（LOTO）逐 fold 指标、汇总、提前量、静默 trace 误报率 |
| `roc_pr.png` / `timeseries.png` | ROC/PR 曲线；每条测试 trace 的真实恶化区间与预测概率时间线 |

## 2. 训练出处

- 日期：2026-12-05；数据：仓库 `data/` 顶层的 12 条正式 trace（11-30 十个点位 + 12-04 重采的 outage_far + 11-29 的 A_1）；
- 数据集：19335 个样本，正例 4654（24.1%）（口径见 `data/README.md` 第 4 节）；
- 划分：留一 trace（LOTO），注入与断连条目参与训练、干净条目也参与；阈值在训练集 5 折 OOF 概率上选取，不在测试集调参；
- 复现：

  ```powershell
  python ml\build_dataset.py --traces "data/probe_*.csv" --out ml\artifacts\dataset.csv
  python ml\train_predictor.py --data ml\artifacts\dataset.csv --split trace --out ml\artifacts\trace --seed 0
  ```

## 3. 参考指标（不是最终实验结论）

- 干净 trace（A_1、far_corridor、good_3m_open、good_corner、good_desk_2、person_3m）上误报 ≤0.67 次/分钟（两个不训练的基线为 0）；
- outage 条目上逻辑回归对照 AUC 0.96 / F1 0.93；主模型（hgb）全部含事件 fold 的平均 AUC 0.73；
- 预测提前量中位 4.4 s（P90 5.0 s，88 个事件）；
- 特征重要性（AUC 下降）第一是 `loss_rate`，其后是 `rtt_p95`。

## 4. 加载与推理

```python
import joblib
b = joblib.load(r"models\model.joblib")
# x 为按 b["features"] 顺序的 13 个特征（由 ml/build_dataset.py 的 compute_rows 口径计算）
p = b["model"].predict_proba(x)[0, 1]
degrade = p >= b["threshold"]          # True = 预测未来 1 s 内恶化
```

调度器不直接用这个包，而是经 `runtime/predictor.py` 的 `Predictor` 加载（同一份模型包；特征算好后在 `runtime/episode.py` 里逐拍调用 `proba`），判定阈值取 0.50。风险等级 0/1/2、升降档规则见 `docs/04-预测器.md` 第 8 节。

## 5. 注意

- 重训后本目录不会自动更新；新模型以 `ml/artifacts/trace/` 为准，确认后手动覆盖本目录并更新本说明的日期与指标。
- 调度器里单样本推理一次约 1–4 ms（含 scikit-learn 的调用开销），一拍 1 秒；scikit-learn 即可加载，不需要 GPU。
- 模型包是 pickle，概率和 numpy / scikit-learn 的版本有关。入库模型记录的训练版本是 scikit-learn 1.9.1（本机复现环境：Python 3.14.3、numpy 2.4.4）；换一组库版本后实测一半以上的窗口概率会变（最大差 0.68），少数动作跟着变——原因是斜率特征的浮点噪声被模型学进去了，见 `docs/04-预测器.md` 第 8 节。调度器把训练时和运行时的版本写进每回合的 `meta.json`。
