import json,urllib.request,time
H={'User-Agent':'Mozilla/5.0','Referer':'https://music.163.com/','Cookie':'os=pc'}
def get(u):
    r=urllib.request.Request(u,headers=H)
    return json.loads(urllib.request.urlopen(r,timeout=25).read())
radios={795024988:'hanser直播曲目精选',795016133:'hanser直播歌单备用',527210650:'憨憨hanser直播歌单~',984417700:'hanser(天真无邪初夏夏)',967816857:'hanser(妄想税w)',961127873:'hanser(YL烟祭)',969474432:'hanser(一颗胡桃Q)'}
out=[]
for rid,name in radios.items():
    off=0;tot=None
    while True:
        d=get(f'https://music.163.com/api/dj/program/byradio?radioId={rid}&limit=200&offset={off}')
        tot=d.get('count')
        ps=d.get('programs') or []
        for p in ps:
            out.append({'radio':rid,'radio_name':name,'pid':p.get('id'),'name':p.get('name'),'createTime':p.get('createTime'),'desc':(p.get('description') or '')[:200]})
        off+=len(ps)
        if not ps or off>=(tot or 0) or off>4000: break
        time.sleep(0.4)
    print(rid,name,tot,len([x for x in out if x['radio']==rid]))
json.dump(out,open('ne_programs.json','w'),ensure_ascii=False,indent=1)
print('total',len(out))
