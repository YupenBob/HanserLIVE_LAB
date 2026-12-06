#!/usr/bin/env python3
"""Bing RSS search (works without captcha), returns items."""
import subprocess, re, html, json, sys, time, urllib.parse

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36'

def rss(q, first=1, count=30):
    url = ('https://www.bing.com/search?q=' + urllib.parse.quote(q)
           + f'&format=rss&count={count}&first={first}')
    p = subprocess.run(['curl','-s','-m','25','-A',UA,
                        '-H','Accept-Language: zh-CN,zh;q=0.9,en;q=0.8', url],
                       capture_output=True)
    x = p.stdout.decode('utf-8','ignore')
    items = []
    for it in re.findall(r'<item>(.*?)</item>', x, re.S):
        def g(tag):
            m = re.search(rf'<{tag}[^>]*>(.*?)</{tag}>', it, re.S)
            return html.unescape(re.sub(r'<[^>]+>','',m.group(1))).strip() if m else ''
        items.append({'title': g('title'), 'link': g('link'),
                      'desc': g('description')[:300], 'date': g('pubDate')})
    return items, len(x)

if __name__ == '__main__':
    qs = json.load(open(sys.argv[1]))
    out = {}
    for q in qs:
        items, n = rss(q)
        out[q] = items
        print(f"[{len(items):2d}] {q}", flush=True)
        for it in items[:6]:
            print("     ", it['title'][:90], "|", it['link'][:110])
        time.sleep(1.0)
    json.dump(out, open(sys.argv[2],'w'), ensure_ascii=False, indent=1)
