import json,urllib.request,time
H={'User-Agent':'Mozilla/5.0','Referer':'https://music.163.com/','Cookie':'os=pc'}
def get(u):
    return json.loads(urllib.request.urlopen(urllib.request.Request(u,headers=H),timeout=25).read())
radios={965778329:'hanser录播(湛藍二次方)',795687466:'hanser直播(买手买脚)',964931828:'Hanser 直播翻唱(酒驾婴儿车)',984417700:'hanser(天真无邪初夏夏)',527210650:'憨憨hanser直播歌单~',795016133:'hanser直播歌单备用',961127873:'hanser(YL烟祭)',967816857:'hanser(妄想税w)',969474432:'hanser(一颗胡桃Q)',973014711:'Hanser铃声',1215878528:'Hanser和你一起读书',794820700:'YUKIri直播歌单~',961676876:'hanser(路人金先生)',796085896:'hanser(瑩曦風)',961340301:'hanser(求hanser赐名)',985008654:'hanser(Hanser家的小琴)'}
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
            out.append({'radio':rid,'radio_name':name,'pid':p.get('id'),'name':p.get('name'),'createTime':p.get('createTime'),'duration':p.get('duration'),'desc':(p.get('description') or '')[:300]})
        off+=len(ps)
        if not ps or off>=(tot or 0) or off>3000: break
        time.sleep(0.5)
    print(rid,name,tot)
json.dump(out,open('ne_programs2.json','w'),ensure_ascii=False,indent=1)
print('total',len(out))
