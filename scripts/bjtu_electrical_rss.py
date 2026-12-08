import argparse,asyncio,hashlib,html,json,re,xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime,timezone
from email.utils import format_datetime
from urllib.parse import parse_qs,urlparse
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

BASE='https://job.bjtu.edu.cn'
URLS=[BASE+'/frontpage/bjtu/html/index.html',BASE+'/frontpage/bjtu/html/recruitmentinfoList.html',BASE+'/frontpage/bjtu/html/recruitmentFairList.html?type=3']
OUTPUT=Path('docs/bjtu-electrical.xml')
STATE=Path('docs/bjtu-electrical-state.json')
PROFILES=json.loads(Path('data/bjtu-company-profiles.json').read_text())
DIRECT=('国家电网','南方电网','南网','电科院','电力科学研究院','电气装备','金风科技','华为数字能源','南瑞','许继','中国西电','特变电工','中广核','中国广核','电力设计院')
TECH=('电气','电力','能源','光伏','储能','风电','输变电','配电','继电保护','牵引供电','电机','电力电子','变流','逆变','智能电网','电站')
def profile(s):
 for p in PROFILES:
  if any(a.lower() in s.lower() for a in p['aliases']):return p
 if re.search(r'(?<!中)国网',s) or '国家电网' in s:
  return dict(name='国家电网系统相关单位',background='公告名称显示为国家电网系统单位或专场活动；准确的招聘法人主体、岗位和用工方式，应以学校公告为准。',focus='电网运行、输配电、建设、规划、科研等（需逐岗位核实）',source='https://www.sgcc.com.cn/')
 if '南方电网' in s:
  return dict(name='南方电网系统相关单位',background='公告名称显示为南方电网系统单位或专场活动；具体企业、岗位和任职资格须以学校公告为准。',focus='电网运行、配电、新能源消纳、储能等（需逐岗位核实）',source='https://www.csg.cn/')
def accept(s):
 if len(s)<6 or len(s)>160 or '中国网安' in s:return False
 return bool(profile(s)) or any(t in s for t in DIRECT+TECH) or bool(re.search(r'(?<!中)国网',s))


# Keep distinct families and accept cross-format aliases only when independently
# verified (job IDs) or when a visit actually followed a redirect (fair IDs).
ROUTES={
 '/f/recruitmentinfo/show':('job','recruitmentId'),
 '/frontpage/bjtu/html/recruitmentinfoForm.html':('job','positionDetailId'),
 '/f/recruitmentfair/show':('fair','recruitmentFairId'),
 '/frontpage/bjtu/html/recruitmentFairForm.html':('fair-form','id'),
 '/f/bilateralchosefair/show':('bilateral','bilateralChoseFairId'),
}
LINKS='a[href*="/show?"], a[href*="recruitmentinfoForm.html?"], a[href*="recruitmentFairForm.html?"]'
READY={
 'home':'a[href*="/f/bilateralchosefair/show?"], a[href*="/f/recruitmentFair/show?"], a[href*="recruitmentFairForm.html?"]',
 'jobs':'a[href*="/f/recruitmentinfo/show?"], a[href*="recruitmentinfoForm.html?"]',
 'fairs':'a[href*="/f/recruitmentFair/show?"], a[href*="/f/bilateralchosefair/show?"], a[href*="recruitmentFairForm.html?"]',
}
FIELDS=re.compile(r'^(需求专业|工作地点)\s*[：:]\s*(.+)',re.S)
SPECIFIC=re.compile(r'电气|电力系统|输变电|配电|继电保护|牵引供电|电力电子|电机与电器|新能源|储能|电网|光伏|风电')
SAFE_ID=re.compile(r'[0-9a-fA-F]{32}')

def identity(link):
 u=urlparse(link)
 if u.scheme!='https' or u.netloc!='job.bjtu.edu.cn': return None
 if 'recruitmentFairForm.html' == u.path.rsplit('/',1)[-1] and u.path.startswith('/frontpage/bjtu/html/'):
  route=('fair-form','id')
 else: route=ROUTES.get(u.path.lower()) or ROUTES.get(u.path)
 if not route: return None
 kind,param=route
 q={k.lower():v for k,v in parse_qs(u.query).items()}
 value=q.get(param.lower(),q.get('id',[]) if kind=='bilateral' else [])
 if len(value)!=1 or not SAFE_ID.fullmatch(value[0]): return None
 return (kind,value[0].lower())

def normalize(text):
 return ' '.join((text or '').split())

def date(s):
 return format_datetime(datetime.fromisoformat(s.replace('Z','+00:00')).astimezone(timezone.utc))

async def row_links(page):
 values=await page.locator(LINKS).evaluate_all("""els=>els.map(e=>({
   title:(e.innerText||e.title||'').trim(),link:e.href
 }))""")
 return [{**v,'title':normalize(v['title'])} for v in values if v['title'] and identity(v['link'])]

async def scan(context,label,url):
 page=await context.new_page()
 result=[]
 try:
  response=await page.goto(url,wait_until='domcontentloaded',timeout=35000)
  if response and not response.ok:
   raise ValueError(f'HTTP {response.status}')
  await page.locator(READY[label]).first.wait_for(state='visible',timeout=23000)
  found=await row_links(page)
  result.extend(found)
  if label=='jobs' and found:
   more=page.get_by_role('link',name='下一页',exact=True)
   if await more.count() and await more.first.is_visible():
    first=await page.locator(READY[label]).first.get_attribute('href')
    await more.first.click(timeout=6000)
    await page.wait_for_function(
      "(a)=>{const e=document.querySelector(a.selector);return e && e.getAttribute('href') !== a.first}",
      arg={'selector':READY[label],'first':first},timeout=12000)
    found2=await row_links(page)
    result.extend(found2)
    print('JOBS page 2:',len({v['link'] for v in found2}-{v['link'] for v in found}),flush=True)
 except (PlaywrightTimeout,ValueError) as error:
  print('LIST incomplete',label,type(error).__name__,flush=True)
 finally:
  await page.close()
 print('LIST',label,len(result),flush=True)
 return result

async def details(context,sem,item):
 title,link=item['title'],item['link']
 kind=identity(link)[0]
 async with sem:
  page=await context.new_page()
  try:
   response=await page.goto(link,wait_until='domcontentloaded',timeout=20000)
   if response and not response.ok: return ('detail_unavailable',None)
   target=identity(page.url)
   if not target: return ('detail_unavailable',None)
   if kind=='job':
    block=page.locator('td').filter(has_text=re.compile(r'^\s*(?:需求专业|工作地点)[：:]'))
    if not await block.count():
     await block.first.wait_for(state='visible',timeout=8000)
    grouped={}
    for raw in await block.all_inner_texts():
     field=FIELDS.match(raw.strip())
     if field:
      grouped.setdefault(field[1],[]).append(normalize(field[2]))
    majors='；'.join(dict.fromkeys(grouped.get('需求专业',[])))[:420]
    location='；'.join(dict.fromkeys(grouped.get('工作地点',[])))[:180]
    if not majors and not location: return ('detail_unavailable',None)
    if not (SPECIFIC.search(majors) or accept(title)): return ('not_electrical',None)
    return ('accepted',{**item,'resolved':page.url,'major':majors,'location':location,
                        'basis':'需求专业' if SPECIFIC.search(majors) else '招聘标题'})
   # Fair pages do not use the job-specific major field. Keep the conservative
   # title/profile filter, and don't report the fair venue as a work location.
   if accept(title):
    return ('accepted',{**item,'resolved':page.url,'basis':'招聘会标题'})
   return ('not_electrical',None)
  except PlaywrightTimeout:
   return ('detail_unavailable',None)
  except Exception as error:
   print('DETAIL error',kind,type(error).__name__,flush=True)
   return ('detail_unavailable',None)
  finally:
   await page.close()

async def scrape():
 async with async_playwright() as p:
  browser=await p.chromium.launch(args=['--no-sandbox'])
  try:
   context=await browser.new_context(locale='zh-CN')
   home,jobs,fairs=await asyncio.gather(*(scan(context,label,url)
     for label,url in zip(('home','jobs','fairs'),URLS)))
   if not jobs:
    raise RuntimeError('Job listing did not load; existing feed unchanged')
   found={}
   for item in jobs+home+fairs:
    k=identity(item['link'])
    if k not in found: found[k]=item
   selected=[v for k,v in found.items() if k[0]=='job' or accept(v['title'])]
   sem=asyncio.Semaphore(3)
   checked=await asyncio.gather(*(details(context,sem,v) for v in selected))
   job_checked=[status for v,(status,_) in zip(selected,checked) if identity(v['link'])[0]=='job']
   print('DETAIL', {k:sum(s==k for s,_ in checked) for k in
          ('accepted','not_electrical','detail_unavailable')},'candidates',len(found),flush=True)
   if not job_checked or sum(s!='detail_unavailable' for s in job_checked)*2<len(job_checked):
    raise RuntimeError('Too many job detail pages unavailable; existing feed unchanged')
   return [item for status,item in checked if status=='accepted']
  finally:
   await browser.close()

def merge(previous,new,now):
 saved={k:dict(v) for k,v in previous.items()}
 by_url={}
 for guid,row in saved.items():
  for link in (row.get('link',''),row.get('resolved','')):
   if identity(link): by_url.setdefault(identity(link),guid)
 for row in new:
  candidate=dict(row)
  original,resolved=identity(row['link']),identity(row['resolved'])
  if not original or not resolved: continue
  if original[0]=='job' and original!=resolved: continue
  if original[0]!='job' and resolved[0]=='job': continue
  old_ids={by_url[k] for k in (original,resolved) if k in by_url}
  if len(old_ids)>1:
   print('IDENTITY conflict; preserving existing records',flush=True)
   continue
  guid=next(iter(old_ids)) if old_ids else hashlib.sha256(row['link'].encode()).hexdigest()[:24]
  prior=saved.get(guid,{})
  for field in ('major','location'):
   if not candidate.get(field): candidate.pop(field,None)
  saved[guid]={**prior,**candidate,'id':guid,'first_seen':prior.get('first_seen',now)}
  by_url[original]=by_url[resolved]=guid
 return dict(sorted(saved.items(),key=lambda kv:kv[1]['first_seen'],reverse=True)[:250])

def render(saved,now):
 feed='https://infinitems599.github.io/Animation_flow/bjtu-electrical.xml'
 ET.register_namespace('atom','http://www.w3.org/2005/Atom')
 rss=ET.Element('rss',version='2.0');channel=ET.SubElement(rss,'channel')
 for k,v in [('title','北交大电气就业情报'),('link',BASE),('description','电气能源相关招聘和宣讲会，附经公开资料核验的企业背景'),('language','zh-CN'),('lastBuildDate',date(now))]:
  ET.SubElement(channel,k).text=v
 ET.SubElement(channel,'{http://www.w3.org/2005/Atom}link',{'href':feed,'rel':'self','type':'application/rss+xml'})
 for item in saved.values():
  el=ET.SubElement(channel,'item')
  for k,v in [('title',item['title']),('link',item.get('resolved') or item['link']),('guid',item['id']),('pubDate',date(item['first_seen']))]:
   ch=ET.SubElement(el,k);ch.text=v
   if k=='guid':ch.set('isPermaLink','false')
  desc='<p>来源：北京交通大学就业资讯网</p>'
  for label,field in [('筛选依据','basis'),('需求专业','major'),('工作地点','location')]:
   if item.get(field): desc+=f'<p><b>{label}：</b>{html.escape(item[field])}</p>'
  p=profile(item['title'])
  if p:
   desc+='<p><b>企业背景：</b>'+html.escape(p['background'])+'</p><p><b>电气方向：</b>'+html.escape(p['focus'])+'</p><p><a href="'+html.escape(p['source'],quote=True)+'">核验来源</a></p>'
  else:desc+='<p>企业背景待进一步核实。筛选结果不代表全部岗位均招电气专业。</p>'
  desc+='<p><a href="'+html.escape(item.get('resolved') or item['link'],quote=True)+'">查看学校原始信息</a></p>'
  ET.SubElement(el,'description').text=desc
 return ET.tostring(rss,encoding='utf-8',xml_declaration=True)

def main():
 parser=argparse.ArgumentParser()
 parser.add_argument('--preview-dir',type=Path)
 args=parser.parse_args()
 previous=json.loads(STATE.read_text(encoding='utf-8'))['items'] if STATE.exists() else {}
 new=asyncio.run(scrape())
 now=datetime.now(timezone.utc).isoformat()
 saved=merge(previous,new,now)
 print('RSS total',len(saved),'new',len(saved.keys()-previous.keys()),flush=True)
 if saved==previous and not args.preview_dir:
  print('No RSS changes',flush=True)
  return
 if not saved:
  raise RuntimeError('No validated or historical records; refusing to publish empty feed')
 dest=args.preview_dir if args.preview_dir else OUTPUT.parent
 dest.mkdir(parents=True,exist_ok=True)
 payload=render(saved,now)
 ET.fromstring(payload)
 for filename,content in ((STATE.name,(json.dumps({'items':saved},ensure_ascii=False,indent=2)+'\n').encode('utf-8')),(OUTPUT.name,payload)):
  file=dest/filename
  temp=file.with_suffix(file.suffix+'.tmp')
  temp.write_bytes(content)
  temp.replace(file)

if __name__=='__main__': main()
