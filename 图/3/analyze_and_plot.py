#!/usr/bin/env python3
"""Reproduce three-seed person-paired statistics and Chinese paper figures.

Run from the extracted bundle: python analyze_and_plot.py --data data
No LLM calls, API credentials or network access are required.
"""
from pathlib import Path
import argparse,subprocess,sys,json,hashlib,platform
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import Patch
from matplotlib.lines import Line2D
from fontTools.ttLib import TTCollection

COMMIT='36b04dddddba6291a6a64fd848f350f50e95d0e7'
SEEDS=[101,102,103]
ARMS=['baseline_low_friction','high_friction_low_assist','low_friction_high_assist']
NAMES=['正常环境','高摩擦低辅助','低摩擦高辅助']
SHORT=['正常','高摩擦','高辅助']
COLORS=['#35668A','#AC5147','#477B65']
STYLES=['-','--','-.']
MARKERS=['o','s','^']
HATCHES=['','///','xx']
METRICS=['helplessness_score','trust_in_apps','avoidance_tendency','mean_domain_efficacy']
CAT_NAMES=['自己开始','获助后开始','进入后未动手','其他选择','技术未知']
CATS=['independent_start','help_then_start','avoid_before_start','other','unknown']

def fonts(cache,explicit=None):
    candidates=[Path('/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc'),Path('/System/Library/Fonts/Supplemental/Songti.ttc')]
    font=Path(explicit) if explicit else next((p for p in candidates if p.exists()),None)
    if font is None:
        for name in ['Noto Serif CJK SC','Source Han Serif SC','SimSun','Songti SC']:
            try:font=Path(fm.findfont(name,fallback_to_default=False));break
            except ValueError:pass
    if font is None:raise RuntimeError('Install Noto Serif CJK SC, or pass --cjk-font /path/to/font.')
    if font.suffix.lower() in ['.ttc','.otc']:
        fs=TTCollection(str(font)).fonts
        face=next((f for f in fs if 'Noto Serif CJK SC' in str(f['name'].getDebugName(1)) or 'Source Han Serif SC' in str(f['name'].getDebugName(1))),fs[0])
        cache.mkdir(parents=True,exist_ok=True);font=cache/'cjk-serif.otf';face.save(font)
    fm.fontManager.addfont(str(font));family=fm.FontProperties(fname=str(font)).get_name()
    plt.rcParams.update({'font.family':['Liberation Serif','DejaVu Serif',family],
        'mathtext.fontset':'stix','font.size':10,'axes.labelsize':10,'axes.titlesize':11,
        'axes.linewidth':.7,'xtick.labelsize':9,'ytick.labelsize':9,'xtick.direction':'in',
        'ytick.direction':'in','axes.unicode_minus':False,'pdf.fonttype':3,'ps.fonttype':3,
        'savefig.dpi':300,'figure.facecolor':'white','axes.facecolor':'white'})
    return family

def save(fig,out,name):
    fig.savefig(out/(name+'.pdf'),metadata={'Title':name,'Author':'Independent reanalysis','Subject':COMMIT,'CreationDate':None})
    fig.savefig(out/(name+'.png'),dpi=300)
    plt.close(fig)

def clean(ax):
    ax.spines[['top','right']].set_visible(False)
    ax.set_axisbelow(True);ax.grid(axis='y',color='#DFDFDF',lw=.5)

def figure1(counts,out):
    stages=['entered','operation_started','assisted_start','midway_exit','success']
    labels=['进入办理','实际开始','其中：获助开始','中途退出','成功办成']
    fig,axes=plt.subplots(3,1,figsize=(7.5,8.7),sharey=True)
    fig.subplots_adjust(left=.10,right=.98,top=.92,bottom=.15,hspace=.40)
    for i,(seed,ax) in enumerate(zip(SEEDS,axes)):
        d=counts[(counts.period=='D4-6')&(counts.seed==seed)].set_index(['arm','metric'])
        for k,arm in enumerate(ARMS):
            x=np.arange(len(stages))+(k-1)*.25
            vals=[int(d.loc[(arm,e),'observed_yes']) for e in stages]
            den=[int(d.loc[(arm,e),'ascertainable']) for e in stages]
            ax.bar(x,vals,width=.24,color=COLORS[k],edgecolor='#333333',lw=.5,hatch=HATCHES[k],zorder=2)
            for xx,y,n in zip(x,vals,den):
                ax.text(xx,y+1.5,f'{y}/{n}',ha='center',va='bottom',fontsize=8.2,rotation=0)
        ax.set_xticks(range(5),labels)
        ax.set_ylim(0,91);ax.set_yticks([0,20,40,60,80]);ax.set_ylabel('已观察到的次数')
        ax.set_title(f'({chr(97+i)}) 种子 {seed}：第 4–6 天',loc='left',pad=8)
        clean(ax)
    handles=[Patch(facecolor=c,edgecolor='#333333',hatch=h,label=n) for c,h,n in zip(COLORS,HATCHES,NAMES)]
    fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.53,.982),ncol=3,frameon=False)
    notes=[
        '每个世界每轮预定 81 次机会（27 人 × 3 天）；柱顶为已发生 / 该指标可判定机会。',
        '获助开始是实际开始的子集；中途退出、成功是不同结局。技术未知不记为未发生。',
        '三轮已记录操作成功比例：正常 65/167；高摩擦 21/153；高辅助 81/178。',
        '来源：focal_daily.csv 的 ascertainable_events；固定提交 36b04dd，种子 101–103。']
    for i,line in enumerate(notes):fig.text(.10,.107-i*.027,line,fontsize=8.3,color='#333333')
    save(fig,out,'fig1_process_three_seeds')

def first_choices(fc,plot_data):
    d=fc[fc.day.eq(7)].copy()
    def cat(r):
        if r.contact_status!='observed':return 'unknown'
        return r.action if r.action in CATS[:3] else 'other'
    d['category']=d.apply(cat,axis=1)
    d.to_csv(plot_data/'fig2_first_choices_rows.csv',index=False)
    cnt=d.groupby(['seed','arm','category']).size().rename('n').reset_index()
    cnt.to_csv(plot_data/'fig2_first_choices_counts.csv',index=False)
    return d,cnt

def figure2(fc,out,plot_data):
    d,cnt=first_choices(fc,plot_data)
    fills=['#EDEDED','#B8B8B8','#666666','#FFFFFF','#FFFFFF']
    hatch=['','','','//','xx']
    fig,axes=plt.subplots(1,3,figsize=(8.6,5.3),sharey=True)
    fig.subplots_adjust(left=.075,right=.985,top=.86,bottom=.28,wspace=.19)
    for seed,ax in zip(SEEDS,axes):
        sub=d[d.seed==seed]
        for j,arm in enumerate(ARMS):
            vals=[int(((sub.arm==arm)&(sub.category==c)).sum()) for c in CATS]
            assert sum(vals)==27
            bottom=0
            for k,n in enumerate(vals):
                if n:
                    ax.bar(j,n,bottom=bottom,width=.68,color=fills[k],edgecolor='#555555',hatch=hatch[k],lw=.6)
                    ax.text(j,bottom+n/2,str(n),ha='center',va='center',fontsize=9.5,color='white' if k==2 else '#111111')
                bottom+=n
            ax.text(j,28,f'{27-vals[-1]}/27',ha='center',va='bottom',fontsize=9)
        ax.set_xticks(range(3),['正常\n环境','高摩擦\n低辅助','低摩擦\n高辅助'])
        for t,c in zip(ax.get_xticklabels(),COLORS):t.set_color(c)
        ax.set_ylim(0,31.5);ax.set_yticks([0,5,10,15,20,25])
        ax.set_title(f'种子 {seed}',pad=12)
        clean(ax)
    axes[0].set_ylabel('首次选择人数')
    handles=[Patch(facecolor=fills[k],edgecolor='#555555',hatch=hatch[k],label=CAT_NAMES[k]) for k in range(5)]
    fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.52,.99),ncol=5,frameon=False,fontsize=9)
    fig.text(.53,.19,'此前的环境（第 4–6 天）；第 7 天当前环境均恢复正常',ha='center',fontsize=10)
    notes=['时间：第 7 天首次接触服务券任务；每列预定 27 人，柱顶为可判定 / 预定人数。',
           '其他选择包括日常 App 与办理其他任务；技术未知单列，不填作未动手。三轮是同一批人重复。',
           '来源：first_contact.csv 的 action、contact_status；固定提交 36b04dd，种子 101–103。']
    for i,line in enumerate(notes):fig.text(.075,.112-i*.041,line,fontsize=8.5,color='#333333')
    save(fig,out,'fig2_day7_three_seeds')

def figure3(psych,domains,out,plot_data):
    p=psych[(psych.phase=='initial')|(psych.phase=='end')].copy()
    p['time']=p.day.where(p.phase!='initial',0)
    m=p.groupby(['seed','arm','time'])[METRICS].mean().reset_index()
    m.to_csv(plot_data/'fig3_psychology_seed_means.csv',index=False)
    # Person-first, then equal people; all three seeds are present for all snapshots.
    person=p.groupby(['person','arm','time'])[METRICS].mean().reset_index()
    grand=person.groupby(['arm','time'])[METRICS].mean().reset_index()
    grand.to_csv(plot_data/'fig3_psychology_person_weighted_means.csv',index=False)
    dmean=domains.groupby(['seed','person','arm','day','phase']).task_self_efficacy.mean().sort_index()
    recorded=psych.set_index(['seed','person','arm','day','phase']).mean_domain_efficacy.sort_index()
    assert np.allclose(dmean,recorded)
    for seed in SEEDS:
        common=psych.query("seed==@seed and arm=='common' and day==3 and phase=='end'").set_index('person')[METRICS].sort_index()
        for arm in ARMS:
            initial=psych.query("seed==@seed and arm==@arm and day==4 and phase=='before'").set_index('person')[METRICS].sort_index()
            assert np.allclose(common,initial)
    fig,axes=plt.subplots(2,2,figsize=(7.7,6.2))
    fig.subplots_adjust(left=.10,right=.98,top=.85,bottom=.24,hspace=.41,wspace=.25)
    titles=['(a) 无助感','(b) 对数字服务的信任','(c) 回避倾向','(d) 平均任务自我效能（六领域）']
    for ax,col,title in zip(axes.flat,METRICS,titles):
        ax.axvspan(3,6,color='#F1F1F1',zorder=0)
        ax.axvline(3,color='#888888',ls=':',lw=.9);ax.axvline(6,color='#888888',ls=':',lw=.9)
        for seed in SEEDS:
            common=m[(m.seed==seed)&(m.arm=='common')].sort_values('time')
            ax.plot(common.time,common[col],color='#777777',lw=.75,alpha=.45)
            for k,arm in enumerate(ARMS):
                g=m[(m.seed==seed)&(m.arm==arm)].sort_values('time')
                x=[3]+g.time.tolist();y=[common[common.time==3][col].iloc[0]]+g[col].tolist()
                ax.plot(x,y,color=COLORS[k],ls=STYLES[k],lw=.8,alpha=.33)
        common=grand[grand.arm=='common'].sort_values('time')
        ax.plot(common.time,common[col],color='#333333',marker='D',ms=4,lw=1.8)
        for k,arm in enumerate(ARMS):
            g=grand[grand.arm==arm].sort_values('time')
            ax.plot([3]+g.time.tolist(),[common[common.time==3][col].iloc[0]]+g[col].tolist(),color=COLORS[k],ls=STYLES[k],marker=MARKERS[k],ms=4,lw=1.9)
        ax.set_xticks(range(8),['初始','1','2','3','4','5','6','7']);ax.set_xlim(-.15,7.2)
        ax.set_title(title,loc='left',fontsize=10.3);ax.set_ylabel('分');clean(ax)
    axes[1,0].set_xlabel('模拟日（日末）');axes[1,1].set_xlabel('模拟日（日末）')
    handles=[Line2D([0],[0],color='#333333',marker='D',lw=1.7,label='共同历史')]+[
        Line2D([0],[0],color=COLORS[i],ls=STYLES[i],marker=MARKERS[i],lw=1.8,label=NAMES[i]) for i in range(3)]
    fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.53,.985),ncol=4,frameon=False,fontsize=9.3)
    fig.text(.52,.913,'第 3 天末分叉；第 7 天 00 时恢复共同环境，保留个人状态',ha='center',fontsize=9.3)
    notes=['粗线：先对每人三个种子平均，再对 27 人等权；细线：各种子 27 人均值（不是置信区间）。',
           '前三天同一种子内共享历史；各分数由程序规则更新，属于内部状态，不是真实心理测量。',
           '来源：psychology.csv 的 initial/end，domain_efficacy.csv；分数范围 0–100，各小图纵轴不同。',
           '时间：七天；固定提交 36b04dd；种子 101、102、103。']
    for i,line in enumerate(notes):fig.text(.10,.132-i*.032,line,fontsize=8.1,color='#333333')
    save(fig,out,'fig3_psychology_three_seeds')

def select_table(effects):
    rows=[]
    specs=[('D4-6','operation_started',0,1,'干预期：实际开始'),
           ('D4-6','help_sent',0,1,'干预期：求助'),
           ('D4-6','lower_avoid',0,1,'干预期：进入后未动手')]
    specs += [('D4-6','success',a,b,'干预期：办成') for a,b in [(0,1),(0,2),(1,2)]]
    for metric,label in [('independent_start','第7天：首次自主开始'),('help_sent','第7天：首次求助'),('not_started','第7天：首次未开始本项任务')]:
        specs += [('D7_first',metric,0,b,label) for b in [1,2]]
    for period,metric,a,b,label in specs:
        mode='complete_3days' if period=='D4-6' else 'observed_first'
        r=effects[(effects.period==period)&(effects.metric==metric)&(effects.from_arm==ARMS[a])&(effects.to_arm==ARMS[b])&(effects['mode']==mode)].iloc[0].to_dict()
        r.update(label=label,contrast=SHORT[b]+' − '+SHORT[a]);rows.append(r)
    return pd.DataFrame(rows)

def num(v):
    return '0.0' if abs(v)<.05 else f'{v:+.1f}'

def table_preview(table,out):
    fig,ax=plt.subplots(figsize=(8.0,6.5));ax.axis('off');fig.subplots_adjust(left=.025,right=.99,top=.93,bottom=.25)
    body=[];last=None
    for _,r in table.iterrows():
        label=r.label if r.label!=last else '';last=r.label
        body.append([label,r.contrast,str(int(r.n_people)),num(r.diff_pp),f'[{num(r.ci_low_pp)}, {num(r.ci_high_pp)}]'])
    t=ax.table(cellText=body,colLabels=['结局','世界对比','人物数','差值（百分点）','95% 描述性区间'],
        cellLoc='right',colLoc='center',colWidths=[.32,.23,.10,.14,.21],bbox=[0,0,1,1])
    t.auto_set_font_size(False);t.set_fontsize(8.8)
    for (i,j),cell in t.get_celld().items():
        cell.set_facecolor('white');cell.visible_edges='';cell.set_linewidth(.6)
        if j<2:cell.get_text().set_ha('left')
        if i==0:cell.visible_edges='TB';cell.get_text().set_fontweight('bold')
        if i==len(body):cell.visible_edges='B'
    fig.text(.035,.975,'表 1  三种子同人配对效应',fontsize=12,va='top')
    notes=['差值：表中减号左侧世界减右侧世界。先求同人同种子差，再对种子平均，最后人物等权。',
        '干预期为第 4–6 天，要求每人物每种子双方三日可判定；第 7 天仅比较有效首次选择。',
        '“进入后未动手”采用 lower_avoid；“未开始本项任务”还包括日常活动和其他任务选择。',
        '50,000 次人物配对 bootstrap，重采样种子 20261130；缺失不记为零，未作多重比较校正。',
        '区间仅描述这批人物和三轮记录，不是现实老人总体或未观察到重复运行的置信区间。',
        '来源：focal_daily.csv、first_contact.csv；仿真种子 101–103；固定提交 36b04dd。']
    for i,n in enumerate(notes):fig.text(.035,.20-i*.032,n,fontsize=8.0)
    save(fig,out,'table1_paired_effects_preview')

def latex(table,out):
    lines=[r'\begin{table}[p]',r'\centering',r'\caption{三种子正式实验的核心同人配对效应}',
           r'\label{tab:paired-three-seeds}',r'\small',r'\setlength{\tabcolsep}{4pt}',
           r'\begin{tabular}{@{}llrrr@{}}',r'\toprule',r'结局 & 世界对比 & 人物数 & 差值（百分点） & 95\%描述性区间 \\',r'\midrule']
    previous=None
    for _,r in table.iterrows():
        if previous is not None and r.label!=previous:lines.append(r'\addlinespace[3pt]')
        label=r.label if previous!=r.label else '';previous=r.label
        contrast=r.contrast.replace('−','$-$')
        lines.append(f'{label} & {contrast} & {int(r.n_people)} & {num(r.diff_pp)} & [{num(r.ci_low_pp)}, {num(r.ci_high_pp)}] '+r'\\')
    lines += [r'\bottomrule',r'\end{tabular}',r'\par\vspace{5pt}',r'\begin{minipage}{\linewidth}\footnotesize',
      r'注：高摩擦、高辅助分别指高摩擦低辅助、低摩擦高辅助；差值按表中减号左侧世界减右侧世界计算。先在同一人物、同一种子内比较世界，第4--6天要求对应指标双方三日均可判定；再对该人物可配对种子求平均，最后人物等权汇总。第7天仅使用已确认首次选择。',
      r'进入后未动手采用 lower\_avoid；未开始本项任务还包括日常活动与其他任务，不等于退出一切数字服务。95\%描述性区间为50,000次人物配对bootstrap百分位区间，重采样种子20261130，未作多重比较校正。区间不代表真实老人总体或未观察到的重复运行不确定性。技术缺失不记为零。',
      r'来源：focal\_daily.csv、first\_contact.csv；种子101、102、103；固定提交\texttt{36b04dd}。',r'\end{minipage}',r'\end{table}']
    (out/'table1.tex').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    caps=[('fig1_process_three_seeds','fig:process',
       '第4--6天指定医疗任务的办理过程。三个面板分别为种子101、102、103；每世界每轮预定81个人物--任务机会。柱高为观察次数，柱顶为次数/该指标可判定机会，技术未知数为81减相应分母，不按未发生处理。获助开始是实际开始的子集；中途退出与成功是不同结局。图示次数为描述性汇总，人物配对效应见表\\ref{tab:paired-three-seeds}。来源：focal\\_daily.csv的ascertainable\\_events字段。'),
      ('fig2_day7_three_seeds','fig:day7',
       '第7天首次面对社区服务券任务的实际选择。列标签表示第4--6天此前的环境，第7天当前外部环境全部恢复正常。每列预定27人，柱顶为可判定人数/27，技术未知单列。获助后开始表示请求送达并实际开始操作，进入后未动手不同于中途退出；其他选择包括日常App与办理其他任务。三个种子是同一批人物的重复，不是81个独立人物。本图不等同于日终累计结果。来源：first\\_contact.csv的action与contact\\_status字段。'),
      ('fig3_psychology_three_seeds','fig:psychology',
       '七天心理内部状态轨迹。初始点为第一天开始前，其余点为日末；粗线先对每人三个种子平均，再对27人等权，细线为各种子27人均值，并非置信区间。前三天同一种子内共享历史，第3天末分叉，第7天00时恢复相同环境但不重置状态。分数由程序根据模拟经历更新，不是独立的人类心理测量。自我效能为六领域算术平均，各小图纵轴范围不同。来源：psychology.csv的initial/end快照及domain\\_efficacy.csv。')]
    figures=[]
    for filename,label,cap in caps:
        figures += [r'\begin{figure}[p]',r'\centering',r'\includegraphics[width=\linewidth,height=0.77\textheight,keepaspectratio]{'+filename+'.pdf}',
                    r'\caption{'+cap+' 固定提交36b04dd，种子101--103。}',r'\label{'+label+'}',r'\end{figure}',r'\clearpage']
    (out/'captions.tex').write_text('\n'.join(figures)+'\n',encoding='utf-8')
    main=r'''\documentclass[UTF8,fontset=none,zihao=-4]{ctexart}
\usepackage[a4paper,margin=18mm]{geometry}
\usepackage{fontspec,graphicx,booktabs,caption,array,hyperref}
\IfFontExistsTF{Liberation Serif}{\setmainfont{Liberation Serif}}{\setmainfont{TeX Gyre Termes}}
\IfFontExistsTF{Noto Serif CJK SC}{\setCJKmainfont{Noto Serif CJK SC}\setCJKsansfont{Noto Serif CJK SC}\setCJKmonofont{Noto Serif CJK SC}}{\setCJKmainfont{FandolSong-Regular}[Extension=.otf]}
\captionsetup{font=small,labelfont=bf}
\hypersetup{hidelinks}
\begin{document}
\input{captions.tex}
\input{table1.tex}
\clearpage
\section*{可用于论文的结果分析}
\input{results_paragraph.tex}
\end{document}
'''
    (out/'paper_figures.tex').write_text(main,encoding='utf-8')

def verify(data,plot_data,psych,env):
    hashes=[];missing=[]
    for line in (data/'SHA256SUMS').read_text().splitlines():
        if not line.strip():continue
        sha,name=line.split(maxsplit=1);name=name.strip().lstrip('*')
        f=data/name
        if not f.exists():missing.append(name);continue
        actual=hashlib.sha256(f.read_bytes()).hexdigest()
        assert actual==sha,(name,'hash mismatch');hashes.append(name)
    ecols=['friction_level','malicious_friction_level','complexity_level','risk_level','assist_level','accessibility_level','human_support_level']
    assert (env[env.day==7][ecols]==1).all().all()
    return {'commit':COMMIT,'seeds':SEEDS,'n_people':27,'input_files_hash_checked':hashes,
            'manifest_files_not_downloaded':missing,'d7_environment_all_normal':True,
            'python':platform.python_version(),'numpy':np.__version__,'pandas':pd.__version__,'matplotlib':matplotlib.__version__}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',type=Path,default=Path('data'))
    parser.add_argument('--out',type=Path,default=Path('.'))
    parser.add_argument('--bootstrap-reps',type=int,default=50000)
    parser.add_argument('--bootstrap-seed',type=int,default=20261130)
    parser.add_argument('--cjk-font',default=None)
    parser.add_argument('--skip-statistics',action='store_true')
    args=parser.parse_args();root=args.out.resolve();out=root/'paper';pdout=root/'plot_data'
    out.mkdir(parents=True,exist_ok=True);pdout.mkdir(parents=True,exist_ok=True)
    if not args.skip_statistics:
        subprocess.run([sys.executable,str(Path(__file__).parent/'scripts/recompute_statistics.py'),'--data',str(args.data.resolve()),'--out',str(pdout),'--bootstrap-reps',str(args.bootstrap_reps),'--bootstrap-seed',str(args.bootstrap_seed)],check=True)
    counts=pd.read_csv(pdout/'daily_counts.csv');effects=pd.read_csv(pdout/'effects_all.csv')
    fc=pd.read_csv(args.data/'first_contact.csv');psych=pd.read_csv(args.data/'psychology.csv')
    domains=pd.read_csv(args.data/'domain_efficacy.csv');env=pd.read_csv(args.data/'environment.csv')
    family=fonts(root.parent/'font_cache',args.cjk_font)
    figure1(counts,out);figure2(fc,out,pdout);figure3(psych,domains,out,pdout)
    table=select_table(effects);table.to_csv(pdout/'table1_data.csv',index=False)
    table_preview(table,out);latex(table,out)
    checks=verify(args.data,pdout,psych,env);checks.update(font=family,bootstrap_reps=args.bootstrap_reps,bootstrap_seed=args.bootstrap_seed)
    (root/'verification.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2))
    print('Saved figures and LaTeX sources to',out)

if __name__=='__main__':main()
