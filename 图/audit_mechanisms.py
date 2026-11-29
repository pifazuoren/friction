from pathlib import Path
import json
import numpy as np
import pandas as pd
import argparse
parser=argparse.ArgumentParser(description='Recompute strategy, probability and reminder evidence from seed 101 CSVs.')
parser.add_argument('--data',type=Path,default=Path('data'))
parser.add_argument('--out',type=Path,default=Path('results/derived/mechanism'))
args=parser.parse_args()
SRC=args.data
OUT=args.out
OUT.mkdir(parents=True,exist_ok=True)
KEYS=['attempt_self','seek_help_then_attempt','avoid']
def obj(x):
    return json.loads(x) if isinstance(x,str) and x else {}
def norm_floor(x):
    v=np.maximum(np.array([x.get(k,0) for k in KEYS],dtype=float),.05);return dict(zip(KEYS,v/v.sum()))
def mixed(rule,llm):
    return norm_floor({k:.3*rule[k]+.7*llm[k] for k in KEYS})
def action(prob,u):
    for k,c in zip(KEYS,np.cumsum([prob[k] for k in KEYS])):
        if u<=c:return k
    return KEYS[-1]
df=pd.read_csv(SRC/'decision_chain.csv');d=df[df.day.ge(4)].copy()
for c in ['raw_llm_scores','rule_probabilities','llm_probabilities','final_probabilities','retry_review']:
    d[c]=d[c].map(obj)
checks=[]
for _,r in d[d.strategy_draw.notna()].iterrows():
    pr=mixed(r.rule_probabilities,r.llm_probabilities) if r.strategy_source=='hybrid_blended' else norm_floor(r.rule_probabilities)
    err=max(abs(pr[k]-r.final_probabilities[k]) for k in KEYS)
    checks.append({'arm':r.arm,'person':r.person,'day':int(r.day),'max_probability_error':err,'sample_matches':action(pr,r.strategy_draw)==r.sampled_strategy})
check=pd.DataFrame(checks);check.to_csv(OUT/'probability_reconstruction.csv',index=False)
paired=[]
for arm in ['high_friction_low_assist','low_friction_high_assist']:
    a=d[d.arm.eq('baseline_low_friction')&d.day.between(4,6)&d.strategy_source.eq('hybrid_blended')]
    b=d[d.arm.eq(arm)&d.day.between(4,6)&d.strategy_source.eq('hybrid_blended')]
    j=a.merge(b,on=['person','day','task_id'],suffixes=('_normal','_other'))
    summ={'arm':arm,'paired_decisions':len(j),'unique_people':j.person.nunique()}
    for c,k in [('raw_llm_scores','avoid_score'),('rule_probabilities','avoid'),('llm_probabilities','avoid'),('final_probabilities','avoid')]:
        for side in ['normal','other']:
            summ[c+'_'+side]=float(j[c+'_'+side].map(lambda x:x[k]).mean())
    paired.append(summ)
first=d[d.day.eq(7)&d.hour.eq(9)]
swap=[]
for person in ['P01','P12','P14','P19','P26']:
    rows={r.arm:r for _,r in first[first.person.eq(person)].iterrows()}
    normal=rows['baseline_low_friction']
    for arm,r in rows.items():
        row={k:r[k] for k in ['arm','person','strategy_source','raw_llm_scores','rule_probabilities','llm_probabilities','final_probabilities','strategy_draw','sampled_strategy','outcome']}
        if normal.llm_probabilities and r.llm_probabilities:
            row['normal_rules_other_llm']=action(mixed(normal.rule_probabilities,r.llm_probabilities),r.strategy_draw)
            row['other_rules_normal_llm']=action(mixed(r.rule_probabilities,normal.llm_probabilities),r.strategy_draw)
        swap.append(row)
case_rows=[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,dict) else v for k,v in row.items()} for row in swap]
pd.DataFrame(case_rows).to_csv(OUT/'day7_key_cases.csv',index=False,encoding='utf-8-sig')
r=pd.read_csv(SRC/'reminder_due_audit.csv')
h=pd.read_csv(SRC/'focal_hours.csv')
remcounts=r.groupby(['arm','accepted_choice']).size().reset_index(name='n').to_dict('records')
summary={'reconstruction':{'n':len(check),'max_error':float(check.max_probability_error.max()),'matching_actions':int(check.sample_matches.sum())},'strategy_sources_D4_D7':d.strategy_source.value_counts(dropna=False).astype(int).to_dict(),'paired_stage_scores':paired,'day7_examples':swap,'reminder_audit':{'n':len(r),'contains_continue':int(r.continue_menu.str.startswith('continue_goal@').sum()),'task_started':int(r.task_started.sum()),'counts':remcounts},'all_actual_starts_after_9':int(h[h.hour.gt(9)].operation_started.fillna(0).sum()),'all_entered_after_9':int(h[h.hour.gt(9)].entered.fillna(0).sum())}
(OUT/'mechanism_recomputed.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,default=str))
print(json.dumps({k:v for k,v in summary.items() if k!='day7_examples'},ensure_ascii=False,indent=2,default=str))
print('SWAPS')
for r in swap:
    print({k:v for k,v in r.items() if k in ['person','arm','normal_rules_other_llm','other_rules_normal_llm','sampled_strategy']})
