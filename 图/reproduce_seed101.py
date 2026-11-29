#!/usr/bin/env python3
"""Recompute seed 101 from person-level source CSVs; export paper figures/table.

This program does not use paired_effects.csv, summary.json or the authors' report
to calculate results. Those source files are retained unchanged for comparison.
Run: python reproduce_seed101.py --data data --out results
"""
from __future__ import annotations
import argparse
import hashlib
import json
import platform
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.colors import ListedColormap
from matplotlib.patches import Patch, Rectangle
from matplotlib.lines import Line2D

COMMIT='f6e00d8b171cccd3a2b1139df57b43aa29722296'
SOURCE_PATH='report/2026结项/仓库发布/2026-11-29/formal-week-27/seed-101'
ARMS=['baseline_low_friction','high_friction_low_assist','low_friction_high_assist']
NAMES={ARMS[0]:'正常环境',ARMS[1]:'高摩擦低辅助',ARMS[2]:'低摩擦高辅助'}
SHORT={ARMS[0]:'正常',ARMS[1]:'高摩擦',ARMS[2]:'高辅助'}
COLORS={ARMS[0]:'#35668A',ARMS[1]:'#AC5147',ARMS[2]:'#477B65'}
STYLES={ARMS[0]:'-',ARMS[1]:'--',ARMS[2]:'-.'}
MARKERS={ARMS[0]:'o',ARMS[1]:'s',ARMS[2]:'^'}
HATCHES={ARMS[0]:'',ARMS[1]:'///',ARMS[2]:'xx'}
PAIRS=[(ARMS[0],ARMS[1]),(ARMS[0],ARMS[2]),(ARMS[1],ARMS[2])]
EVENTS=['entered','operation_started','independent_start','help_sent','help_delivered',
        'assisted_start','scheduled_defer','left_pending','explicit_drop',
        'lower_avoid','midway_exit','success']
ACTION_LABELS={'independent_start':'自己办','help_then_start':'求助后办',
               'avoid_before_start':'进入后未动手','habitual_app':'继续日常 App'}
ACTION_TEXT={'independent_start':'自办','help_then_start':'求助',
             'avoid_before_start':'未动手','habitual_app':'日常'}
METRICS=['helplessness_score','trust_in_apps','avoidance_tendency','mean_domain_efficacy']

def dump(obj,path):
    Path(path).write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')

def bootstrap_mean(values,reps,seed):
    x=np.asarray(values,dtype=float)
    rng=np.random.default_rng(seed)
    means=x[rng.integers(0,len(x),size=(reps,len(x)))].mean(axis=1)*100
    return np.quantile(means,[.025,.975]).tolist()

def exact_bootstrap(values,scale):
    """Exact percentile check for discrete person differences on a 1/scale grid."""
    v=np.rint(np.asarray(values)*scale).astype(int)
    assert np.allclose(v/scale,values)
    lo,hi=v.min(),v.max()
    pmf=np.bincount(v-lo,minlength=hi-lo+1)/len(v)
    dist=np.array([1.])
    for _ in v: dist=np.convolve(dist,pmf)
    grid=(np.arange(len(dist))+len(v)*lo)/(len(v)*scale)*100
    return [float(grid[np.searchsorted(np.cumsum(dist),p)]) for p in [.025,.975]]

def load_data(data):
    files=['focal_daily','first_contact','psychology','reliability','decision_chain',
           'reminder_due_audit','domain_efficacy','focal_hours','hours','profiles','environment']
    ds={f:pd.read_csv(data/(f+'.csv')) for f in files}
    for f,df in ds.items():
        if 'seed' in df: assert set(df.seed.dropna())=={101},(f,'not seed101')
    for f in ['focal_daily','first_contact']:
        assert len(ds[f])==324
        assert not ds[f].duplicated(['person','arm','day']).any()
    fd=ds['focal_daily']
    parsed=pd.json_normalize(fd.ascertainable_events.map(json.loads));parsed.index=fd.index
    for col in EVENTS: fd['v_'+col]=pd.to_numeric(parsed[col],errors='coerce')
    fd['v_not_started']=1-fd.v_operation_started
    ds['first_contact']['not_started']=1-ds['first_contact'].operation_started
    assert (fd.entered_count<=1).all(), 'Same-day repeat would need event-level plots'
    assert (fd.operation_started_count<=1).all()
    return ds

def counts(ds):
    fd=ds['focal_daily'];rows=[]
    for period,days in [('D4-6',[4,5,6]),('D7',[7])]:
        for arm in ARMS:
            g=fd[(fd.arm==arm)&fd.day.isin(days)]
            for event in EVENTS+['not_started']:
                v=g['v_'+event]
                rows.append(dict(period=period,arm=arm,event=event,scheduled=len(g),
                                 observed_yes=int(v.sum()),known_no=int((v==0).sum()),
                                 ascertainable=int(v.notna().sum()),unknown=int(v.isna().sum())))
    return pd.DataFrame(rows)

def paired(ds,reps,seed):
    fd=ds['focal_daily'];fc=ds['first_contact'];rows=[]
    specs=[('D4-6','success'),('D4-6','lower_avoid'),('D7_first','independent_start'),
           ('D7_first','help_sent'),('D4-6','not_started'),('D7_first','not_started')]
    for period,event in specs:
        days=[4,5,6] if period=='D4-6' else [7]
        d=fd if period=='D4-6' else fc[fc.contact_status=='observed']
        col='v_'+event if period=='D4-6' else event
        w=d[d.day.isin(days)].pivot(index=['person','day'],columns='arm',values=col)
        for from_arm,to_arm in PAIRS:
            eligible=w[[from_arm,to_arm]].dropna()
            for mode in (['complete_3days','common_observed_days'] if period=='D4-6' else ['observed_first']):
                p=eligible.copy()
                if mode=='complete_3days':
                    n=p.groupby(level='person').size()
                    ids=n[n==3].index
                    p=p[p.index.get_level_values('person').isin(ids)]
                by=p.groupby(level='person').mean()
                dif=by[to_arm]-by[from_arm]
                lo,hi=bootstrap_mean(dif,reps,seed)
                ex=exact_bootstrap(dif,3 if period=='D4-6' else 1) if mode!='common_observed_days' else [None,None]
                rows.append(dict(period=period,metric=event,from_arm=from_arm,to_arm=to_arm,mode=mode,
                                 n_people=len(by),n_paired_days=len(p),from_rate=by[from_arm].mean(),
                                 to_rate=by[to_arm].mean(),mean_change_pp=dif.mean()*100,
                                 ci95_low_pp=lo,ci95_high_pp=hi,exact_ci_low_pp=ex[0],exact_ci_high_pp=ex[1],
                                 positive=int((dif>0).sum()),negative=int((dif<0).sum()),unchanged=int((dif==0).sum()),
                                 included_people=';'.join(by.index),excluded_people=';'.join(sorted(set(fd.person)-set(by.index)))))
    allrows=pd.DataFrame(rows)
    main=allrows[((allrows.period=='D4-6')&allrows.metric.isin(['success','lower_avoid'])&
                 (allrows['mode']=='complete_3days'))|((allrows.period=='D7_first')&
                 allrows.metric.isin(['independent_start','help_sent']))].copy()
    return main,allrows

def quality(ds,data):
    r=ds['reliability'];totals=r[r.person=='ALL'].set_index('arm')
    assert int(totals.loc['common','replay_hours'])==1944
    assert int(totals.loc[ARMS,'expected_hours'].sum())==7776
    assert int(totals.loc[ARMS,'technical_hours'].sum())==21
    assert int(totals.loc[ARMS,'valid_plans'].sum())==7755
    psych=ds['psychology'];assert not psych.duplicated(['arm','person','day','phase']).any()
    common=psych[(psych.arm=='common')&(psych.day==3)&(psych.phase=='end')].set_index('person')
    for arm in ARMS:
        before=psych[(psych.arm==arm)&(psych.day==4)&(psych.phase=='before')].set_index('person')
        assert np.allclose(common[METRICS].sort_index(),before[METRICS].sort_index())
    assert not psych[METRICS].isna().any().any()
    domain=ds['domain_efficacy']
    grouped=domain.groupby(['arm','person','day','phase']).task_self_efficacy
    assert (grouped.size()==6).all()
    mean6=grouped.mean().sort_index()
    saved_mean=psych.set_index(['arm','person','day','phase']).mean_domain_efficacy.sort_index()
    assert np.allclose(mean6,saved_mean)
    env=ds['environment'];ecols=['friction_level','malicious_friction_level','complexity_level',
                               'risk_level','assist_level','accessibility_level','human_support_level']
    assert (env[env.day==7][ecols]==1).all().all()
    f7=ds['first_contact'].query('day==7')
    assert len(f7)==81 and (f7.contact_status=='observed').all() and (f7.first_contact_hour==9).all()
    hashes={};bad=[]
    for line in (data/'SHA256SUMS').read_text().splitlines():
        sha,filename=line.split(maxsplit=1);filename=filename.strip()
        p=data/filename
        if p.is_file():
            got=hashlib.sha256(p.read_bytes()).hexdigest();hashes[filename]=got
            if got!=sha:bad.append(filename)
    assert not bad,bad
    return dict(publication_commit=COMMIT,simulation_seed=101,csv_count=len(list(data.glob('*.csv'))),
                hashes_checked=len(hashes),hash_mismatches=bad,hashes=hashes,
                common_replay_hours=1944,branch_hours=7776,valid_branch_hours=7755,technical_hours=21,
                valid_fraction=7755/7776,first_day7_complete=81,
                shared_D3_states_verified=True,D7_environment_verified=True,
                fallback_counts=ds['decision_chain'].query('day>=4 and entered==1').strategy_source.value_counts().to_dict())

def strategy_check(ds):
    c=ds['decision_chain'].query('day>=4 and entered==1').copy();rows=[]
    keys=['attempt_self','seek_help_then_attempt','avoid']
    for _,r in c.iterrows():
        rule=json.loads(r.rule_probabilities)
        llm=json.loads(r.llm_probabilities) if isinstance(r.llm_probabilities,str) else {}
        final=json.loads(r.final_probabilities)
        if r.strategy_source=='hybrid_blended':
            v=np.array([.7*llm[k]+.3*rule[k] for k in keys])
        else:v=np.array([rule[k] for k in keys])
        v=np.maximum(v,.05);v/=v.sum()
        err=max(abs(v[i]-final[k]) for i,k in enumerate(keys))
        chosen=keys[min(np.searchsorted(np.cumsum(v),r.strategy_draw,side='right'),2)]
        assert err<1e-8,(r.person,r.day,err)
        assert chosen==r.sampled_strategy==r.actual_action,(r.person,r.day,chosen)
        rows.append({'arm':r.arm,'person':r.person,'day':int(r.day),'max_probability_error':err,
                     'source':r.strategy_source,'action_reproduced':True})
    return pd.DataFrame(rows)

def choose_fonts(cache,explicit=None):
    if explicit:fp=Path(explicit)
    else:
        candidates=[Path('/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc'),
                    Path('/System/Library/Fonts/Supplemental/Songti.ttc')]
        fp=next((p for p in candidates if p.exists()),None)
        if fp is None:
            for family in ['Source Han Serif SC','Noto Serif CJK SC','SimSun','Songti SC']:
                try:fp=Path(fm.findfont(family,fallback_to_default=False));break
                except ValueError:pass
        if fp is None:raise RuntimeError('Install Noto Serif CJK SC / Source Han Serif SC, or pass --cjk-font.')
    if fp.suffix.lower() in ['.ttc','.otc']:
        from fontTools.ttLib import TTCollection
        fonts=TTCollection(str(fp)).fonts
        f=next((f for f in fonts if 'Noto Serif CJK SC' in str(f['name'].getDebugName(1)) or
                'Source Han Serif SC' in str(f['name'].getDebugName(1))),fonts[0])
        cache.mkdir(parents=True,exist_ok=True)
        target=cache/'cjk-serif.otf';f.save(target);fp=target
    fm.fontManager.addfont(str(fp));family=fm.FontProperties(fname=str(fp)).get_name()
    plt.rcParams.update({'font.family':['Liberation Serif','DejaVu Serif',family],
                         'mathtext.fontset':'stix','font.size':9.5,'axes.labelsize':10,
                         'axes.titlesize':11,'axes.linewidth':.7,'xtick.labelsize':9,
                         'ytick.labelsize':9,'xtick.direction':'in','ytick.direction':'in',
                         # Noto Serif CJK OTF contains CFF outlines. Type 3 embeds
                         # those outlines as vectors; Type 42 can lose CJK glyphs
                         # in PDF readers even when the PNG looks correct.
                         'axes.unicode_minus':False,'pdf.fonttype':3,'ps.fonttype':3,
                         'savefig.dpi':300,'figure.facecolor':'white','axes.facecolor':'white'})
    return family

def savefig(fig,out,name):
    fig.savefig(out/(name+'.pdf'),facecolor='white',metadata={'Title':name,'Author':'Independent reanalysis',
                'Subject':'Seed 101; commit '+COMMIT,'CreationDate':None})
    fig.savefig(out/(name+'.png'),dpi=300,facecolor='white')
    plt.close(fig)

def fig1(count,out):
    metrics=['entered','operation_started','midway_exit','success']
    labels=['进入办理','实际开始','中途退出','成功办成']
    fig,ax=plt.subplots(figsize=(7.3,4.5))
    fig.subplots_adjust(left=.09,right=.985,bottom=.25,top=.85)
    x=np.arange(4);width=.245
    for j,arm in enumerate(ARMS):
        t=count[(count.period=='D4-6')&(count.arm==arm)].set_index('event')
        y=[t.loc[m,'observed_yes'] for m in metrics]
        bars=ax.bar(x+(j-1)*width,y,width,color=COLORS[arm],edgecolor='black',linewidth=.5,
                    hatch=HATCHES[arm],label=NAMES[arm],zorder=3)
        for b,m in zip(bars,metrics):
            ax.text(b.get_x()+b.get_width()/2,b.get_height()+1.4,
                    f"{int(t.loc[m,'observed_yes'])}/{int(t.loc[m,'ascertainable'])}",
                    ha='center',va='bottom',fontsize=9)
    ax.axhline(81,color='#666666',lw=.8,ls=(0,(3,3)),zorder=1)
    ax.text(3.45,82.6,'每世界计划 81 次机会',ha='right',va='bottom',fontsize=8.5,color='#444444')
    ax.set_ylim(0,91);ax.set_yticks([0,20,40,60,80]);ax.set_xticks(x,labels)
    ax.set_ylabel('已观察到的次数（人物 × 日任务）')
    ax.spines[['top','right']].set_visible(False);ax.grid(axis='y',alpha=.18,zorder=0)
    fig.legend(handles=ax.get_legend_handles_labels()[0],labels=[NAMES[a] for a in ARMS],
               loc='upper center',bbox_to_anchor=(.54,.97),ncol=3,frameon=False,fontsize=9.5)
    fig.text(.09,.15,'柱顶 = 已发生 / 可判定机会；每世界计划 27 人 × 3 天 = 81 个机会。',fontsize=8.7)
    fig.text(.09,.107,'已记录操作的成功比例：正常 24/62（38.7%）；高摩擦 7/57（12.3%）；高辅助 25/65（38.5%）。',fontsize=8.2)
    fig.text(.09,.06,'来源：focal_daily.csv；使用 ascertainable_events；技术未知不记为零。',fontsize=8.2,color='#444444')
    fig.text(.09,.022,'固定提交 f6e00d8；仿真种子 101。中途退出与成功是开始后的不同结局。',fontsize=8.2,color='#444444')
    savefig(fig,out,'fig1_process_d4_d6')

def fig2(ds,out):
    f7=ds['first_contact'].query('day==7')
    w=f7.pivot(index='person',columns='arm',values='action').reindex(columns=ARMS).sort_index()
    cats=list(ACTION_LABELS);matrix=np.array([[cats.index(w.loc[p,a]) for a in ARMS] for p in w.index])
    fills=['#F7F7F7','#D5D5D5','#969696','#FFFFFF']
    fig,ax=plt.subplots(figsize=(7.3,7.5))
    fig.subplots_adjust(left=.115,right=.70,bottom=.20,top=.90)
    for i in range(27):
        for j in range(3):
            ax.add_patch(Rectangle((j-.5,i-.5),1,1,facecolor=fills[int(matrix[i,j])],edgecolor='none'))
    ax.set_xlim(-.5,2.5)
    ax.set_xticks(np.arange(3),[NAMES[a] for a in ARMS]);ax.xaxis.tick_top()
    for tick,arm in zip(ax.get_xticklabels(),ARMS):tick.set_color(COLORS[arm]);tick.set_fontweight('bold')
    ax.tick_params(axis='both',length=0,pad=7);ax.set_yticks(np.arange(27),w.index,fontsize=9)
    ax.set_xticks(np.arange(-.5,3,1),minor=True);ax.set_yticks(np.arange(-.5,27,1),minor=True)
    ax.grid(which='minor',color='#AFAFAF',linewidth=.4);ax.tick_params(which='minor',length=0)
    for i,person in enumerate(w.index):
        for j,arm in enumerate(ARMS):ax.text(j,i,ACTION_TEXT[w.loc[person,arm]],ha='center',va='center',fontsize=9.2)
        if w.loc[person].nunique()>1:ax.get_yticklabels()[i].set_fontweight('bold')
    for j,arm in enumerate(ARMS):
        ax.plot([j/3,(j+1)/3],[1.003,1.003],transform=ax.transAxes,color=COLORS[arm],lw=3,clip_on=False)
    ax.set_ylim(26.5,-.5)
    handles=[Patch(facecolor=fills[i],edgecolor='#777777',label=ACTION_LABELS[a]) for i,a in enumerate(cats)]
    fig.legend(handles=handles,loc='upper left',bbox_to_anchor=(.725,.91),frameon=False,
               fontsize=9,labelspacing=1.3,handlelength=1.3)
    fig.text(.745,.68,'首访：第 7 天 09 时\n每列 27 人均可判定\n\n粗体人物：\n至少一个世界改变\n\n22 人选择一致\n5 人出现差异',fontsize=9.2,linespacing=1.7,va='top')
    table=[]
    for cat in cats:table.append([int((w[a]==cat).sum()) for a in ARMS])
    tax=fig.add_axes([.115,.085,.585,.095]);tax.axis('off')
    t=tax.table(cellText=table,rowLabels=['自办人数','求助人数','未动手数','日常人数'],
                colLabels=None,cellLoc='center',rowLoc='right',bbox=[0,0,1,1])
    t.auto_set_font_size(False);t.set_fontsize(9)
    for (i,j),cell in t.get_celld().items():
        cell.set_linewidth(0);cell.set_facecolor('white')
        if j>=0:cell.get_text().set_color(COLORS[ARMS[j]])
    fig.text(.115,.041,'来源：first_contact.csv，action；类别互斥。自办、求助均指实际开始操作。',fontsize=8.3)
    fig.text(.115,.017,'固定提交 f6e00d8；种子 101。本图为首次行动，不代表当天最终成功或失败。',fontsize=8.3,color='#444444')
    savefig(fig,out,'fig2_day7_person_choices')
    w.to_csv(out/'derived'/'day7_person_choices.csv',encoding='utf-8-sig')

def fig3(ds,out):
    p=ds['psychology'];end=p[p.phase=='end'];initial=p[(p.arm=='common')&(p.phase=='initial')]
    means=end.groupby(['arm','day'])[METRICS].mean()
    titles=['（a）无助感','（b）对数字服务的信任','（c）回避倾向','（d）平均任务自我效能（六领域）']
    ylims=[(34,48),(44,72),(32,61),(42,48)]
    fig,axes=plt.subplots(2,2,figsize=(7.3,5.5),sharex=True)
    fig.subplots_adjust(left=.09,right=.98,bottom=.21,top=.84,hspace=.32,wspace=.23)
    for ax,m,title,lim in zip(axes.flat,METRICS,titles,ylims):
        common=[initial[m].mean()]+[means.loc[('common',d),m] for d in [1,2,3]]
        ax.axvspan(3,6,color='#F4F4F4',zorder=0)
        ax.axvline(3,color='#888888',lw=.7,ls=':');ax.axvline(6,color='#888888',lw=.7,ls=':')
        ax.plot(range(4),common,color='#262626',lw=1.5,marker='D',ms=3.8,zorder=5)
        for arm in ARMS:
            ys=[common[-1]]+[means.loc[(arm,d),m] for d in range(4,8)]
            ax.plot(range(3,8),ys,color=COLORS[arm],ls=STYLES[arm],marker=MARKERS[arm],
                    markevery=[1,2,3,4],ms=4,lw=1.45,zorder=3)
        ax.set_title(title,loc='left',pad=7,fontsize=10.4)
        ax.set_ylim(*lim);ax.set_xlim(-.15,7.25);ax.set_xticks(range(8),['初始','1','2','3','4','5','6','7'])
        ax.set_ylabel('分');ax.grid(axis='y',alpha=.17);ax.spines[['top','right']].set_visible(False)
        if ax in axes[1,:]:ax.set_xlabel('模拟日（日末）')
    handles=([Line2D([0],[0],color='#262626',marker='D',ms=4,lw=1.4,label='共同历史')]+
             [Line2D([0],[0],color=COLORS[a],ls=STYLES[a],marker=MARKERS[a],ms=4,lw=1.4,label=NAMES[a]) for a in ARMS])
    fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.52,.98),ncol=4,frameon=False,fontsize=9)
    fig.text(.25,.892,'第 3 天末分叉 → 第 4–6 天干预；第 6 天末 → 第 7 天统一环境',fontsize=9,ha='left')
    fig.text(.09,.106,'每个点为 27 人均值。前三天仅绘共同轨迹；第 7 天恢复外部环境，不重置个人状态。',fontsize=8.6)
    fig.text(.09,.064,'来源：psychology.csv 的 initial / end；领域平均效能经 domain_efficacy.csv 复核。',fontsize=8.3)
    fig.text(.09,.025,'分数来自程序更新规则，均为 0–100 分内部状态；各小图纵轴范围不同。种子 101。',fontsize=8.3,color='#444444')
    savefig(fig,out,'fig3_psychology_trajectories')
    means.to_csv(out/'derived'/'psychology_daily_means.csv',encoding='utf-8-sig')

def fmt(x):return ('+' if x>0 else '')+f'{x:.1f}'

def table_preview(main,out):
    labels={('D4-6','success'):'干预期：办成',('D4-6','lower_avoid'):'干预期：进入后未动手',
            ('D7_first','independent_start'):'第7天首次：自主开始',('D7_first','help_sent'):'第7天首次：求助'}
    rows=[];previous=None
    for _,r in main.iterrows():
        key=(r.period,r.metric)
        rows.append([labels[key] if key!=previous else '',SHORT[r.to_arm]+' − '+SHORT[r.from_arm],
                     str(r.n_people),fmt(r.mean_change_pp),f'[{fmt(r.ci95_low_pp)}, {fmt(r.ci95_high_pp)}]'])
        previous=key
    fig,ax=plt.subplots(figsize=(7.3,5.2));ax.axis('off');fig.subplots_adjust(left=.045,right=.98,top=.93,bottom=.30)
    table=ax.table(cellText=rows,colLabels=['指标','世界对比（后减前）','配对人数','差值（百分点）','95% 描述性区间'],
                   colWidths=[.265,.235,.10,.17,.23],cellLoc='right',colLoc='center',bbox=[0,0,1,1])
    table.auto_set_font_size(False);table.set_fontsize(8.5)
    for (i,j),cell in table.get_celld().items():
        cell.visible_edges='';cell.set_facecolor('white');cell.set_linewidth(.65)
        if i==0:cell.visible_edges='TB';cell.get_text().set_fontweight('bold')
        if i==len(rows):cell.visible_edges='B'
        if j in [0,1]:cell.get_text().set_ha('left')
        if j==2:cell.get_text().set_ha('center')
    fig.text(.045,.965,'表 1  核心人物配对效应（仿真种子 101）',fontsize=11,va='top')
    notes=[
        '干预期为第4–6天：仅纳入两世界中该指标三天均可判定的人物，先求每人三项任务的',
        '发生比例，再计算人物等权差。进入后未动手采用 lower_avoid，不包括日常活动。',
        '第7天采用09时首次行动；求助均已送达并开始操作。差值为后列世界减前列世界。',
        '区间为50,000次人物配对重采样的百分位区间，重采样种子20261129；未作多重比较校正。',
        '区间不包含其他仿真种子、LLM重复生成或真实人群抽样的不确定性；缺失不记为零。',
        '来源：focal_daily.csv、first_contact.csv；固定提交 f6e00d8。']
    for i,line in enumerate(notes):fig.text(.045,.24-i*.035,line,fontsize=8.0,va='top')
    savefig(fig,out,'table1_paired_effects')

def latex(main,out):
    labels={('D4-6','success'):'干预期：办成',('D4-6','lower_avoid'):'干预期：进入后未动手',
            ('D7_first','independent_start'):'第7天首次：自主开始',('D7_first','help_sent'):'第7天首次：求助'}
    lines=[r'\begin{table}[htbp]',r'\centering',
           r'\caption{种子101的核心人物配对效应。差值方向为后列世界减前列世界。}',
           r'\label{tab:paired-effects}',r'\small',r'\setlength{\tabcolsep}{5pt}',
           r'\begin{tabular}{llrrr}',r'\toprule',
           r'指标 & 世界对比（后减前） & 配对人数 & 差值（百分点） & 95\%描述性区间 \\',r'\midrule']
    previous=None
    for _,r in main.iterrows():
        key=(r.period,r.metric)
        if previous is not None and key!=previous:lines.append(r'\addlinespace[3pt]')
        lab=labels[key] if key!=previous else ''
        contrast=SHORT[r.to_arm]+' $-$ '+SHORT[r.from_arm]
        lines.append(f'{lab} & {contrast} & {r.n_people} & {fmt(r.mean_change_pp)} & [{fmt(r.ci95_low_pp)}, {fmt(r.ci95_high_pp)}] '+r'\\')
        previous=key
    lines += [r'\bottomrule',r'\end{tabular}',r'\vspace{4pt}',
              r'\begin{minipage}{0.98\linewidth}\footnotesize',
              r'注：正常、高摩擦和高辅助分别指正常环境、高摩擦低辅助、低摩擦高辅助。干预期为第4--6天：仅纳入对应两世界中该指标三天均可判定的人物，先计算每人三项任务的发生比例，再求人物等权差。进入后未动手采用 lower\_avoid，不含未接任务的日常活动。第7天采用09时首次接触的已执行选择，27人均有效；求助均已送达并开始操作。',
              r'95\%区间为50,000次人物配对重采样的百分位区间（重采样种子20261129），不含其他仿真种子、LLM重复生成或真实人群抽样的不确定性，未作多重比较校正。缺失不记为零。',
              r'来源：focal\_daily.csv、first\_contact.csv；固定提交\texttt{f6e00d8}，仿真种子101。',
              r'\end{minipage}',r'\end{table}']
    (out/'table1_paired_effects.tex').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    caps=[
      ('fig1_process_d4_d6','fig:process',
       r'第4--6天三个世界的办理过程。每个世界安排27人每天一项任务，共81个人物--任务日。柱高为已观察到的事件次数，柱顶分数为事件次数除以该指标可判定机会数；技术未知单列，不按未发生处理。进入、开始、中途退出与成功并非四种互斥行动，中途退出和成功为开始后的不同结局；本轮每个人日最多一次实际进入。来源：focal\_daily.csv 的 ascertainable\_events 字段。第4--6天任务内容不同，因此日间变化不能单独解释为经历积累。'),
      ('fig2_day7_person_choices','fig:day7',
       r'第7天首次接触新任务时的逐人实际选择。同一行是同一人物，三列依次保留正常、高摩擦低辅助、低摩擦高辅助的历史。第7天当前环境均恢复为相同条件，首次接触均在09时，81个选择均可判定。求助后办表示请求已送达并开始操作；进入后未动手不等于中途退出；日常活动表示本次未接下任务。粗体人物至少在一个世界改变选择，列下列出四类人数。本图不把首次选择等同于全天结局。来源：first\_contact.csv 的 action 字段。'),
      ('fig3_psychology_trajectories','fig:psychology',
       r'七天心理内部状态轨迹。各点为27位半合成人物的均值；初始点为第1天开始前，其他点为日末。前三天仅画一条共同轨迹，第3天末分叉后第4--6天采用三种环境，第7天恢复相同外部环境但不重置状态。自我效能为六任务领域算术均值，各小图纵轴范围不同。分数由程序根据模拟经历更新，不是独立测量到的真实老人心理变化。来源：psychology.csv 的 initial、end 快照；平均领域效能经 domain\_efficacy.csv 交叉复算。')]
    text=['% 需要 graphicx、booktabs、ctex（或已有中文排版配置）。',
          '% 三图均为矢量PDF；正文路径按项目目录调整。']
    for filename,label,caption in caps:
        text += [r'\begin{figure}[p]',r'\centering',
                 r'\includegraphics[width=\linewidth]{'+filename+'.pdf}',
                 r'\caption{'+caption+' 所有图均使用固定提交 '+COMMIT[:7]+' 的种子101数据。}',
                 r'\label{'+label+'}',r'\end{figure}','']
    text += [r'\input{table1_paired_effects.tex}']
    (out/'paper_inserts.tex').write_text('\n'.join(text)+'\n',encoding='utf-8')
    preview=r'''\documentclass[UTF8,fontset=none,zihao=-4]{ctexart}
\usepackage[a4paper,margin=20mm]{geometry}
\usepackage{fontspec,graphicx,booktabs,caption}
\setmainfont{Liberation Serif}
\setCJKmainfont{Noto Serif CJK SC}
\captionsetup{font=small,labelfont=bf}
\pagestyle{empty}
\begin{document}
\input{paper_inserts.tex}
\end{document}
'''
    (out/'preview.tex').write_text(preview,encoding='utf-8')

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--data',type=Path,default=Path('data'))
    ap.add_argument('--out',type=Path,default=Path('results'))
    ap.add_argument('--bootstrap-reps',type=int,default=50000)
    ap.add_argument('--bootstrap-seed',type=int,default=20261129)
    ap.add_argument('--cjk-font',type=str,default=None)
    args=ap.parse_args();out=args.out;out.mkdir(parents=True,exist_ok=True);(out/'derived').mkdir(exist_ok=True)
    ds=load_data(args.data);check=quality(ds,args.data)
    totals=counts(ds);totals.to_csv(out/'derived'/'event_counts.csv',index=False,encoding='utf-8-sig')
    main_table,sensitivity=paired(ds,args.bootstrap_reps,args.bootstrap_seed)
    main_table.to_csv(out/'derived'/'table1_data.csv',index=False,encoding='utf-8-sig')
    sensitivity.to_csv(out/'derived'/'paired_sensitivity.csv',index=False,encoding='utf-8-sig')
    st=strategy_check(ds);st.to_csv(out/'derived'/'strategy_reproduction.csv',index=False)
    ds['reliability'].query("person=='ALL'").to_csv(out/'derived'/'reliability_totals.csv',index=False)
    ds['first_contact'].query("contact_status!='observed'").to_csv(out/'derived'/'first_contact_unverified.csv',index=False)
    unknown=ds['focal_daily'][ds['focal_daily'][['v_'+m for m in EVENTS]].isna().any(axis=1)]
    unknown.to_csv(out/'derived'/'focal_unknown_records.csv',index=False)
    check.update(bootstrap_reps=args.bootstrap_reps,bootstrap_seed=args.bootstrap_seed,
                 python=platform.python_version(),numpy=np.__version__,pandas=pd.__version__,matplotlib=matplotlib.__version__,
                 strategy_rows_checked=len(st),max_strategy_probability_error=float(st.max_probability_error.max()))
    check['cjk_font']=choose_fonts(out.parent/'font_cache',args.cjk_font)
    fig1(totals,out);fig2(ds,out);fig3(ds,out);latex(main_table,out);table_preview(main_table,out)
    # Optional merger: all individual PDFs are vector figures generated above.
    try:
        import fitz
    except ImportError:
        print('PyMuPDF unavailable: individual PDFs saved; combined preview skipped.')
    else:
        combined=fitz.open()
        for filename in ['fig1_process_d4_d6','fig2_day7_person_choices',
                         'fig3_psychology_trajectories','table1_paired_effects']:
            with fitz.open(out/(filename+'.pdf')) as part:
                assert not part[0].get_images(), 'Unexpected raster image in vector PDF'
                combined.insert_pdf(part)
        combined.save(out/'figures_and_table.pdf')
        combined.close()
    dump(check,out/'verification.json')
    print(main_table[['period','metric','from_arm','to_arm','n_people','mean_change_pp','ci95_low_pp','ci95_high_pp']].to_string(index=False))
    print('All figures and LaTeX saved to',out.resolve())

if __name__=='__main__':main()
