const crypto=require('crypto');
const HASH=process.argv[2];
const UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36';
(async()=>{
 try{
  const r=await fetch(`https://v.douyu.com/show/${HASH}`,{headers:{'User-Agent':UA,'Referer':'https://v.douyu.com/'}});
  const html=await r.text();
  const m=html.match(/window\.\$DATA\s*=\s*({[\s\S]*?});/);
  if(!m){console.log(JSON.stringify({ok:false,err:'no $DATA',len:html.length}));return;}
  const data=eval('('+m[1]+')');
  const scripts=[...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)].map(x=>x[1]);
  const decodeScript=scripts[scripts.length-2];
  const names=[...decodeScript.matchAll(/function\s+([a-zA-Z0-9_]+)\(/g)].map(x=>x[1]);
  const pointId=data.ROOM.point_id, vid=data.ROOM.vid;
  const did='d6122a55e9f2d9ff39d9092800001701';
  const s=Math.floor(Date.now()/1000);
  const CryptoJS={MD5:(str)=>crypto.createHash('md5').update(str).digest('hex')};
  const fn=eval(`(function(){${decodeScript};return ${names[0]};})()`);
  const p=fn(pointId,did,s);
  const body=`${p}&vid=${vid}`;
  const res=await fetch('https://v.douyu.com/wgapi/vodnc/front/stream/getStreamUrlWeb',{method:'POST',
    headers:{'User-Agent':UA,'Referer':`https://v.douyu.com/show/${HASH}`,'Content-Type':'application/x-www-form-urlencoded'},body});
  const j=await res.json();
  console.log(JSON.stringify({ok:true,title:data.ROOM.title,vid,pointId,body_len:body.length,resp_code:res.status,data:j},null,1).slice(0,2000));
 }catch(e){console.log(JSON.stringify({ok:false,err:String(e)}))}
})();
