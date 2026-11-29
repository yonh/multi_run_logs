#!/usr/bin/env python3
"""Editable, deterministic SVGs; no business calls. All proposed data is fictional."""
from pathlib import Path
from html import escape
ROOT=Path(__file__).resolve().parent
class SVG:
 def __init__(self,w,h): self.parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}"><rect width="100%" height="100%" fill="#edf2f6"/>']; self.w=w;self.h=h
 def rect(self,x,y,w,h,color='#fff',r=12): self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{color}"/>')
 def text(self,x,y,t,size=15,color='#203047',weight=400): self.parts.append(f'<text x="{x}" y="{y}" font-family="Arial, PingFang SC, sans-serif" font-size="{size}" font-weight="{weight}" fill="{color}">{escape(t)}</text>')
 def button(self,x,y,w,t,color='#086b69'):self.rect(x,y,w,30,color,8);self.text(x+9,y+21,t,12,'#fff',600)
 def save(self,name): (ROOT/name).write_text(''.join(self.parts)+'</svg>')
def shell(s,x,y,title):
 s.rect(x,y,370,685,'#d8e1e9',26);s.rect(x+8,y+8,354,669,'#f6f8fa',20)
 s.text(x+23,y+37,'9:41',12);s.text(x+23,y+73,title,21,weight=600)
 s.rect(x+15,y+626,340,44);s.text(x+30,y+654,'今日打卡       监控管理       总览       设置',12)
def progress(s,x,y,done,total):
 s.rect(x,y,322,70);s.text(x+14,y+28,f'今日完成 {done}/{total}',17,weight=600);s.rect(x+14,y+43,294,8,'#dfe7e9',4)
 if total and done:s.rect(x+14,y+43,294*done/total,8,'#086b69',4)
def row(s,x,y,name,status,confirm=False,done=False):
 s.rect(x,y,322,78);s.rect(x+12,y+14,36,36,'#086b69',9);s.text(x+23,y+39,name[0],18,'#fff');s.text(x+60,y+25,name,15,weight=600)
 s.text(x+60,y+48,status,12,'#506276');s.button(x+258,y+13,52,'打开')
 if confirm:s.button(x+232,y+46,78,'确认打卡','#915600')
def group(s,x,y,title,count,expanded=True,sync=True):
 s.rect(x,y,322,50,'#e1f0ed',12);s.text(x+12,y+31,f'{title} · {count}',16,weight=600)
 if sync:s.button(x+195,y+10,89,'同步本组')
 s.text(x+297,y+31,'−' if expanded else '+',18)
def note(s,x,y,lines):
 for i,t in enumerate(lines):s.text(x,y+i*23,t,14,'#43566c')
s=SVG(1260,1060)
s.text(42,48,'模拟 v02 · 列表卡片与上下展开',28,weight=600)
s.text(42,79,'根据源码重建，未实测；演示数据为虚构。右侧落实模拟输入；非真实确认，分组同步尚未实现。',15)
for x,title in [(65,'改前 · 当前结构'),(720,'改后 · 模拟输入 v02')]:
 s.text(x,126,title,20,weight=600);shell(s,x,147,'今日打卡')
x=89;y=147
s.rect(x,y+92,322,48,'#fdebe8');s.text(x+10,y+112,'未授予使用情况访问权限',12,'#9a3025');s.text(x+10,y+132,'无法检测 App 打开                          去授权',12,'#9a3025')
progress(s,x,y+152,1,3)
row(s,x,y+238,'钉钉','未打卡 · 打开 0 次')
row(s,x,y+326,'飞书','待确认 · 打开 2 次 · 手动',True)
row(s,x,y+414,'微信','已完成 · 打开 3 次',done=True)
note(s,x,y+530,['列表保留原操作与信息，示意重绘。','应用按当前启用列表顺序混排。'])
x=744
progress(s,x,y+92,1,3)
group(s,x,y+180,'未打卡',2)
row(s,x,y+240,'钉钉','未打卡 · 打开 0 次')
row(s,x,y+328,'飞书','待确认 · 打开 2 次 · 手动',True)
group(s,x,y+423,'已打卡',1,True)
row(s,x,y+480,'微信','已完成 · 打开 3 次',done=True)
note(s,x,y+580,['UI-002 仅同步本组；并发规则待答。','UI-003 两组默认展开 · 模拟输入。'])
s.text(493,468,'→',54,'#086b69')
s.rect(42,861,1176,153)
note(s,62,889,['模拟回答：列表卡片、上下默认展开、仅同步本组、保留确认按钮；不构成真实设计或实施授权。',
'UI-004：右侧示例为设备权限已授予场景；无权限时仍保留左侧警告及去授权入口，不删除原有能力。',
'候选操作：卡片“打开”进入 App；手动“确认打卡”完成后移入下组；同步失败不改打卡结果（待确认）。',
'历史稿中的逐条“待上传 N 条”、第三个“未上报”抽屉和时间线未纳入当前已确认范围。',
'下一轮前沿 Q-003 自动同步 / Q-004 转组快照 / Q-005 其余判定；不得自动填写推荐。'])
s.save('01-home.svg')
s=SVG(1260,1030);s.text(42,48,'UI-004 · 三种状态分别验证',28,weight=600);s.text(42,79,'候选状态，未实施。每列是不同场景；不会在“全部完成”页面同时显示“没有监控 App”。',15)
for x,title in [(40,'无监控应用'),(445,'全部完成'),(850,'同步失败')]:s.text(x,122,title,20,weight=600);shell(s,x,142,'今日打卡')
x=64;y=142;progress(s,x,y+98,0,0);s.rect(x,y+198,322,180);s.text(x+24,y+240,'还没有监控的 App',19,weight=600);s.text(x+24,y+272,'去“监控管理”添加应用',14);s.button(x+24,y+306,114,'去监控管理');note(s,x,y+422,['验收：0/0，不显示已完成数据。','空组是否保留标题由后续细化。'])
x=469;progress(s,x,y+98,2,2);group(s,x,y+198,'未打卡',0,True,False);group(s,x,y+262,'已打卡',2,True);row(s,x,y+322,'微信','已完成 · 打开 3 次');row(s,x,y+412,'飞书','已完成 · 手动确认');note(s,x,y+527,['验收：已打卡 2 = 总数 2。','不显示无监控引导。'])
x=874;progress(s,x,y+98,1,3);group(s,x,y+198,'未打卡',2,True,False);s.rect(x,y+258,322,98,'#fdebe8');s.text(x+12,y+286,'本组上传失败',17,'#9a3025',600);s.text(x+12,y+310,'本地打卡结果已保留',13,'#9a3025');s.button(x+233,y+317,77,'重试本组','#9a3025');row(s,x,y+369,'飞书','待确认 · 打开 2 次 · 手动',True);note(s,x,y+494,['不将全局成功冒充本组成功。','转组、重试与后台同步的关系','须由 Q-003 / Q-004 澄清。'])
s.rect(40,865,1180,120);note(s,60,895,['验收约束：打卡状态与上传状态分离；同步失败不会把“已打卡”变回“未打卡”。', '当前代码只提供全局同步信息，分组失败反馈需要新的状态追踪，不能只改展示文案。','此图覆盖关键候选状态，不代表真实接口、并发或离线恢复已实现。'])
s.save('02-states.svg')
