/**
 * Builds strict CSP + window.purrcy postMessage bridge wrapper for opaque-origin
 * <iframe sandbox="allow-scripts"> Mini-Apps (ADR-0018).
 */

export const MINI_APP_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none';"

function escapeScriptJson(value: unknown): string {
  return JSON.stringify(value ?? {})
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029')
}

export function buildSandboxedMiniAppHtml(
  rawHtml: string,
  bridgeToken: string,
  initialState: unknown,
): string {
  const safeToken = escapeScriptJson(bridgeToken)
  const safeState = escapeScriptJson(initialState ?? {})

  const injectedHead = [
    `<meta charset="utf-8">`,
    `<meta name="viewport" content="width=device-width, initial-scale=1">`,
    `<meta http-equiv="Content-Security-Policy" content="${MINI_APP_CSP}">`,
    `<script>(function(){`,
    `const TOKEN=${safeToken};`,
    `let currentState=${safeState};`,
    `const listeners=new Set();`,
    `const pending=new Map();`,
    `let seq=0;`,
    `window.addEventListener('message',function(ev){`,
    `const d=ev&&ev.data;`,
    `if(!d||d.__purrcyMiniApp!==true||d.token!==TOKEN)return;`,
    `if(d.type==='saveAck'&&pending.has(d.reqId)){`,
    `const h=pending.get(d.reqId);pending.delete(d.reqId);`,
    `if(d.ok){currentState=d.state;h.resolve(currentState);}else{h.reject(new Error(d.error||'Save failed'));}`,
    `}else if(d.type==='stateUpdated'){`,
    `currentState=d.state;`,
    `listeners.forEach(function(fn){try{fn(currentState);}catch(e){console.error(e);}});`,
    `}`,
    `});`,
    `function isPlainObj(v){return v!==null&&typeof v==='object'&&!Array.isArray(v);}`,
    `window.purrcy={`,
    `loadState:function(){return Promise.resolve(structuredClone(currentState));},`,
    `saveState:function(next){`,
    `const merged=isPlainObj(currentState)&&isPlainObj(next)?Object.assign({},currentState,next):next;`,
    `currentState=structuredClone(merged);`,
    `return new Promise(function(resolve,reject){`,
    `const reqId=++seq;pending.set(reqId,{resolve:resolve,reject:reject});`,
    `window.parent.postMessage({__purrcyMiniApp:true,token:TOKEN,type:'saveState',reqId:reqId,state:currentState},'*');`,
    `});`,
    `},`,
    `replaceState:function(next){`,
    `currentState=structuredClone(next);`,
    `return new Promise(function(resolve,reject){`,
    `const reqId=++seq;pending.set(reqId,{resolve:resolve,reject:reject});`,
    `window.parent.postMessage({__purrcyMiniApp:true,token:TOKEN,type:'saveState',reqId:reqId,state:currentState},'*');`,
    `});`,
    `},`,
    `onStateChange:function(cb){`,
    `if(typeof cb==='function'){listeners.add(cb);}`,
    `return function(){listeners.delete(cb);};`,
    `}`,
    `};`,
    `})();</script>`,
  ].join('\n')

  const headOpenRe = /<head(\s[^>]*)?>/i
  if (headOpenRe.test(rawHtml)) {
    return rawHtml.replace(headOpenRe, (match) => `${match}\n${injectedHead}`)
  }
  const htmlOpenRe = /<html(\s[^>]*)?>/i
  if (htmlOpenRe.test(rawHtml)) {
    return rawHtml.replace(htmlOpenRe, (match) => `${match}\n<head>\n${injectedHead}\n</head>`)
  }
  return `<!doctype html>\n<html>\n<head>\n${injectedHead}\n</head>\n<body>\n${rawHtml}\n</body>\n</html>`
}
