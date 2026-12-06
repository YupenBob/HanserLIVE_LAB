import json,urllib.request,time
H={'User-Agent':'Mozilla/5.0','Referer':'https://music.163.com/','Cookie':'os=pc'}
def get(u):
    return json.loads(urllib.request.urlopen(urllib.request.Request(u,headers=H),timeout=25).read())
radios={794820700:'YUKIri直播歌单~',527210650:'憨憨hanser直播歌单~',795016133:'hanser直播歌单备用',961127873:'hanser(YL烟祭)',967816857:'hanser(妄想税w)',969474432:'hanser(一颗胡桃Q)',973014711:'Hanser铃声',961676876:'hanser(路人金先生)',796085896:'hanser(瑩曦風)'}
out=[]
for rid,name in radios.items():
    off=0;tot=None
    while True:
        try:
            d=get(f'https://music.163.com/api/dj/program/byradio?radioId={rid}&limit=200&offset={off}')
        except Exception as e:
            print('ERR',rid,e); break
        tot=d.get('count'); ps=d.get('programs') or []
        for p in ps:
            out.append({'radio':rid,'radio_name':name,'pid':p.get('id'),'name':p.get('name'),'createTime':p.get('createTime'),'duration':p.get('duration') or 0,'desc':(p.get('description') or '')[:300]})
        off+=len(ps)
        if not ps or off>=(tot or 0) or off>2000: break
        time.sleep(2)
    print(rid,name,tot,len([x for x in out if x['radio']==rid]))
    time.sleep(2)
json.dump(out,open('ne_programs3.json','w'),ensure_ascii=False,indent=1)
print('total',len(out))
