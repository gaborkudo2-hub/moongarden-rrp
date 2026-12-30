#!/usr/bin/env python3
"""Refresh the exact MoonGarden SKU allowlist from the official AW public CSV + ECB daily XML.
Only rounded consumer price and a boolean availability flag are persisted or logged.
No wholesale prices, stock quantities, credentials, product descriptions, addresses or orders.
"""
import csv,io,urllib.request,datetime,json,pathlib,math,hashlib,xml.etree.ElementTree as ET,decimal,argparse
from collections import defaultdict
P=pathlib.Path(__file__).parent
D=decimal.Decimal
MARKETS={'HU':'HUF','SK':'EUR','CZ':'CZK','AT':'EUR','PL':'PLN','DE':'EUR','BG':'EUR','RO':'RON','SI':'EUR'}
FEED="https://www.aw-dropship.eu/data-feed.csv";ECB="https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ALLOWED_FIELDS={'Product code','Units per outer','Unit RRP','Stock','Available Quantity','Status','For sale'}
def wire(prices,availability):return json.dumps({'prices':prices,'availability':availability},separators=(',',':'),sort_keys=True)
def version(prices,availability):return hashlib.sha256(wire(prices,availability).encode()).hexdigest()
def get(url,timeout=40):
 r=urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'MoonGarden-public-retail-sync/1.0','Accept':'text/csv,application/xml,text/xml;q=0.9,*/*;q=0.1'}),timeout=timeout)
 if r.status!=200 or r.geturl()!=url:r.close();raise ValueError('unexpected feed redirect/status')
 return r
def read_fx(file=None,day=None):
 today=day or datetime.datetime.now(datetime.timezone.utc).date()
 if file:
  x=json.loads(pathlib.Path(file).read_text());stamp=x['asOf'];rates={k:D(str(x[k])) for k in ('HUF','CZK','PLN','RON')}
 else:
  with get(ECB,20) as r:
   b=r.read(128001)
   if len(b)>128000:raise ValueError('oversized ECB document')
  tree=ET.fromstring(b)
  stamp=None;rates={}
  for cube in tree.iter():
   if 'time' in cube.attrib:stamp=cube.attrib['time']
   if 'currency' in cube.attrib and cube.attrib['currency'] in {'HUF','CZK','PLN','RON'}:rates[cube.attrib['currency']]=D(cube.attrib['rate'])
 if set(rates)!={'HUF','CZK','PLN','RON'} or stamp is None:raise ValueError('missing ECB currency')
 if not 0<=(today-datetime.date.fromisoformat(stamp)).days<=7:raise ValueError('ECB snapshot stale')
 for k,lo,hi in [('HUF',100,1000),('CZK',10,100),('PLN',1,20),('RON',1,30)]:
  if not rates[k].is_finite() or not lo<rates[k]<hi:raise ValueError('ECB rate outlier')
 return stamp,{'EUR':D(1),**rates}
def round_rrp(country,rrp,rates):
 cur=MARKETS[country];x=rrp*rates[cur]
 if cur=='EUR':return round(x*100)
 if cur=='HUF':return max(90,round((x-90)/100)*100+90)
 if cur=='CZK':return max(900,(round((x-9)/10)*10+9)*100)
 return max(90,round(x-D('.9'))*100+90)
def extract(reader,allowed):
 if not reader.fieldnames or not ALLOWED_FIELDS.issubset(reader.fieldnames):raise ValueError('AW feed schema changed')
 expected={v['sku'].casefold() for v in allowed.values()};found={}
 for i,row in enumerate(reader):
  if i>=30000:raise ValueError('unexpected AW feed size')
  key=row['Product code'].strip().casefold()
  if key not in expected:continue
  if key in found:raise ValueError('duplicate expected SKU '+key)
  if row['Units per outer'].strip()!='1':raise ValueError('pack size changed '+key)
  rrp=D(row['Unit RRP'].strip())
  if not rrp.is_finite() or not D('.01')<=rrp<=D('10000'):raise ValueError('invalid RRP '+key)
  status=row['Status'].strip().casefold();sale=row['For sale'].strip().casefold();stock=row['Stock'].strip().casefold();q=row['Available Quantity'].strip()
  if status not in {'active','inactive','discontinued','suspended'} or sale not in {'yes','no'}:
   raise ValueError('unrecognized status '+key)
  if q.isdigit():qty=int(q)
  elif not q and stock=='outofstock':qty=0
  else:raise ValueError('unknown stock '+key)
  if qty<0 or qty>10000000:raise ValueError('invalid stock '+key)
  # Quantity used only transiently to compute per-display-product boolean.
  found[key]=(rrp,qty,status=='active' and sale=='yes')
 if set(found)!=expected:raise ValueError('incomplete AW coverage; missing '+str(len(expected-set(found))))
 return found
def build(allowed,found,rates,stamp,day):
 prices={c:{} for c in MARKETS};availability={}
 for ident,v in allowed.items():
  if not ident.isdigit() or not isinstance(v['quantity'],int) or not 1<=v['quantity']<=10:raise ValueError('bad allowlist')
  rrp,qty,sale=found[v['sku'].casefold()]
  amount=rrp*v['quantity']
  for c in MARKETS:prices[c][ident]=round_rrp(c,amount,rates)
  availability[ident]=bool(sale and qty>=v['quantity'])
 return {'schema':1,'asOf':str(day),'fxAsOf':stamp,'version':version(prices,availability),'prices':prices,'availability':availability}
def validate(old,new):
 if set(old['availability'])!=set(new['availability']) or set(old['prices'])!=set(MARKETS):raise ValueError('allowlist changed; review required')
 # Do not silently publish an extreme single RRP/FX jump; retain last good snapshot.
 for c in MARKETS:
  if set(old['prices'][c])!=set(new['prices'][c]):raise ValueError('price scope changed')
  for ident,n in new['prices'][c].items():
   oldn=old['prices'][c][ident]
   if not isinstance(n,int) or n<=0 or n>100000000 or not oldn*.5<=n<=oldn*2:
    raise ValueError('retail outlier; review display ID '+ident)
def main():
 ap=argparse.ArgumentParser();ap.add_argument('--csv',type=pathlib.Path,help='TEST only; local feed fixture');ap.add_argument('--fx',type=pathlib.Path,help='TEST only; verified FX JSON fixture');ap.add_argument('--day',type=datetime.date.fromisoformat);ap.add_argument('--output',type=pathlib.Path,default=P/'rrp-public.json');a=ap.parse_args()
 allowed=json.loads((P/'catalog-allowlist.json').read_text());old=json.loads((P/'rrp-public.json').read_text());day=a.day or datetime.datetime.now(datetime.timezone.utc).date()
 assert len(allowed)==239 and len({v['sku'].casefold() for v in allowed.values()})==237
 stamp,rates=read_fx(a.fx,day)
 if a.csv:
  with a.csv.open(encoding='utf-8-sig',newline='') as f:found=extract(csv.DictReader(f),allowed)
 else:
  with get(FEED) as r:
   # Official feed is ~19 MB; allow bounded 40MB response and stream, discard non-allowlist fields.
   clen=r.headers.get('Content-Length')
   if clen and int(clen)>40000000:raise ValueError('AW feed unexpectedly large')
   found=extract(csv.DictReader(io.TextIOWrapper(r,encoding='utf-8-sig',errors='strict',newline='')),allowed)
 new=build(allowed,found,rates,stamp,day);validate(old,new)
 temp=a.output.with_suffix('.tmp');temp.write_text(json.dumps(new,separators=(',',':'))+'\n');temp.replace(a.output)
 print('Validated 237 supplier codes / 239 display products / nine markets; consumer prices and boolean stock only. Version:',new['version'][:12])
if __name__=='__main__':main()
