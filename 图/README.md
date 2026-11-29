# 论文图表与答辩材料

## 三个种子的论文和答辩

种子 101、102、103 的独立分析、五页论文图表和三页答辩幻灯片位于 `3/`。[分析报告](3/analysis_report.md) · [论文图表 PDF](3/paper_figures.pdf) · [答辩 PowerPoint](3/defense_slides.pptx) · [答辩 PDF](3/defense_slides.pdf)

单图分别展示第 4–6 天的办理过程、第 7 天的首次选择和七天的心理状态。[办理过程](3/fig1_process_three_seeds.pdf) · [首次选择](3/fig2_day7_three_seeds.pdf) · [心理轨迹](3/fig3_psychology_three_seeds.pdf)

论文主文件引用 `captions.tex` 和 `results_paragraph.tex`，绘图脚本的默认统计步骤调用 `scripts/recompute_statistics.py`。从源文件重新构建还需这三份配套文件。[论文主文件](3/paper_figures.tex) · [LaTeX 表格](3/table1.tex) · [绘图脚本](3/analyze_and_plot.py)

## 模型总体框架

[可编辑 SVG](图3-1_数字抵触仿真模型总体框架.svg) · [双倍分辨率 PNG](图3-1_数字抵触仿真模型总体框架_2x.png)

## 种子 101 的论文图表

这一组图表使用提交 `f6e00d8` 发布的种子 101 数据。PDF 供论文排版，PNG 供预览，LaTeX 文件含图注和表格。种子 102、103 与三种子的合并分析各有独立图表。[四页图表 PDF](figures_and_table.pdf) · [LaTeX 插入文件](paper_inserts.tex) · [三种子正式结果](../report/2026结项/仓库发布/2026-11-29/formal-week-27/README.md)

| 内容 | 矢量图 | 预览 |
|---|---|---|
| 第 4–6 天办理、动手、中途退出与办成 | [PDF](fig1_process_d4_d6.pdf) | [PNG](fig1_process_d4_d6.png) |
| 第 7 天 27 人分别怎样选择 | [PDF](fig2_day7_person_choices.pdf) | [PNG](fig2_day7_person_choices.png) |
| 四项模拟心理状态的七天轨迹 | [PDF](fig3_psychology_trajectories.pdf) | [PNG](fig3_psychology_trajectories.png) |
| 人物配对差异与描述性区间 | [PDF](table1_paired_effects.pdf) | [PNG](table1_paired_effects.png) |

在仓库根目录使用装有 NumPy、pandas、Matplotlib 和中文字体的 Python 环境，可直接从公开 CSV 重新绘图。使用 TTC/OTC 字体需要 fontTools，合并多页 PDF 需要 PyMuPDF。默认抽取人物 50,000 次生成论文配对表的区间。正式评分报告采用 4,000 次人物重采样。

```sh
data='report/2026结项/仓库发布/2026-11-29/formal-week-27/seed-101'
out='outputs/seed-101-paper'
python 图/reproduce_seed101.py --data "$data" --out "$out"
python 图/audit_mechanisms.py --data "$data" --out "$out/derived/mechanism"
```
