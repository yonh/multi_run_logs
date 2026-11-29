from pathlib import Path
import shutil,json,subprocess,hashlib
src=Path('/Users/yonh/workspaces/flutter/multi_run_logs/docs/prototypes/checkin-home-v4-2026-10-06/v01'); root=Path('/tmp/v4-prototype-forward-test')
for version in ['v01','v02']:shutil.copytree(src,root/version,dirs_exist_ok=True)
p=root/'v02'; d=json.loads((p/'review.json').read_text()); d['version']='v02';d['from_version']='v01（临时副本；仅模拟测试）';d['project']='【模拟测试，非真实授权】今日打卡首页 · 双抽屉需求评审';d['scope']='仅前向模拟测试：所有新增 confirmed/answered 均指模拟输入，不构成真实用户设计确认或实施授权。'+d['scope']
answer='使用列表卡片，上下都默认展开；每组同步按钮只上传本组；手动待确认保留确认按钮。'
(p/'simulation-input.txt').write_text('模拟用户输入，不是真实用户授权：\n'+answer+'\n')
source='模拟测试输入 simulation-input.txt；非真实用户授权。原话：'+answer
r={x['id']:x for x in d['requirements']};q={x['id']:x for x in d['questions']};u={x['id']:x for x in d['changes']}
r['REQ-003'].update(text='每组手动同步按钮只上传本组记录；自动同步及请求中转组规则仍未决。',status='confirmed',source=source,acceptance=['给定未打卡2项、已打卡1项且请求期间分组不变，点击未打卡同步，仅上传这2项，不含已打卡记录。','给定相同静态分组，点击已打卡同步，仅上传这1项，不含未打卡记录。','请求期间项目转组的快照与响应口径等待 Q-004；不得由“本组”推断。'])
r['REQ-004'].update(text='使用单列列表卡片；首次进入上下两组均默认展开。折叠操作及展开状态记忆尚未明确。',status='confirmed',source=source,acceptance=['给定上下两组各有应用，首次进入首页时两组均展开，直接可见各自的列表卡片。','给定长应用名称，列表仍保留名称、状态和确认入口；允许页面纵向滚动。'])
r['REQ-002']['text']='分组判定及顺序仍建议沿用 isDone；手动待确认保留确认按钮已单独归入 REQ-007，其余定义未获模拟回答。'
r['REQ-002']['source']='E-001/E-002 与设计建议；模拟回答只确认手动确认按钮，未确认全部判定。'
r['REQ-006']['source']='其余权限、空态、全部完成与失败反馈仍为建议；不能由保留确认按钮推定全部接受。'
d['requirements'].append(dict(id='REQ-007',text='手动待确认项目保留“确认打卡”按钮。',status='confirmed',source=source,acceptance=['给定手动模式处于待确认状态，查看对应列表卡片时能找到确认打卡按钮，不得用打开按钮替代。','确认后的分组判定及上传竞争场景仍由 Q-005/Q-004 澄清。'],depends_on=['REQ-001']))
for id,text in [('Q-001','每组同步按钮只上传本组；未回答自动同步或转组时刻。'),('Q-002','使用列表卡片，上下都默认展开。')]:q[id].update(status='answered',answer=text,source=source)
q['Q-005']['question']='除已保留的确认按钮外，是否接受现有完成判定、上下分组顺序及权限/空态/失败规则？'
q['Q-005']['scenario']='模拟回答只覆盖确认按钮；auto opened 是否完成、确认后转组以及异常态仍没有明确回答。'
u['UI-002'].update(before='v01 每组同步按钮的真实请求范围未定',after='v02 模拟选定：手动按钮仅上传本组；自动、快照、重试仍待答',reason='仅落实 Q-001 已回答部分，REQ-005 不随之确认',status='proposed')
u['UI-003'].update(before='v01 单列卡片，上展开下收起',after='v02 单列卡片，上下均默认展开，下组直接呈现已完成应用',reason='Q-002 模拟回答指定，不是实际设计授权',status='confirmed')
d['changes'].append(dict(id='UI-005',requirements=['REQ-007'],before='v01 保留确认按钮为候选设计',after='v02 模拟输入明确要求保留；显示确认打卡按钮',reason='从混合问题中单独记录已回答范围，避免顺带确认 Q-005 其余规则',status='confirmed',boards=['BOARD-001','BOARD-002']))
for b in d['boards']:
 b['status']='draft';b['requirements'].append('REQ-007');b['note']='模拟测试画板，非真实用户确认。'+b['note']
d['boards'][0]['note']='模拟测试：单列列表、两组默认展开、组内手动同步、确认按钮已落实；完成判定和并发规则仍是假设；未确认此版本画板。'
d['verification'].append('前向模拟：Q-001/Q-002 回答，Q-003/Q-004 解锁为前沿但未回答，Q-005 仅确认按钮已拆为 REQ-007；无真实授权。')
(p/'review.json').write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n')
s=(p/'gen.py').read_text().replace('今日打卡首页 · UI 与需求同版评审','模拟 v02 · 列表卡片与上下展开').replace('右侧为待确认候选，不能据图推定分组同步已经实现。','右侧落实模拟输入；非真实确认，分组同步尚未实现。').replace('改后 · 候选方案','改后 · 模拟输入 v02')
s=s.replace("group(s,x,y+423,'已打卡',1,False)","group(s,x,y+423,'已打卡',1,True)\nrow(s,x,y+480,'微信','已完成 · 打开 3 次',done=True)")
s=s.replace("note(s,x,y+510,['UI-001 两组互斥；手动待确认在上组。','UI-002 同步范围先回答 Q-001。','UI-003 默认折叠规则先回答 Q-002。'])","note(s,x,y+580,['UI-002 仅同步本组；并发规则待答。','UI-003 两组默认展开 · 模拟输入。'])")
s=s.replace('REQ-001：两个应用卡片抽屉已来自原话；分组判定、顺序、折叠方式仍明确区分建议与事实。','模拟回答：列表卡片、上下默认展开、仅同步本组、保留确认按钮；不构成真实设计或实施授权。').replace('右侧示例为已授权场景','右侧示例为设备权限已授予场景').replace('请在 index.html 按 REQ/UI/Q ID 反馈；图与需求会在下一版本一起更新。','下一轮前沿 Q-003 自动同步 / Q-004 转组快照 / Q-005 其余判定；不得自动填写推荐。').replace("group(s,x,y+198,'未打卡',0,False,False)","group(s,x,y+198,'未打卡',0,True,False)")
(p/'gen.py').write_text(s)
subprocess.run(['python3',str(p/'gen.py')],check=True)
subprocess.run(['python3','/Users/yonh/workspaces/php/niucloud/.agents/skills/ui-before-after-prototype-v4/scripts/review.py','build',str(p)],check=True)
print('ORIGINAL_UNCHANGED', all(f.read_bytes()==(root/'v01'/f.name).read_bytes() for f in src.iterdir() if f.is_file()))
