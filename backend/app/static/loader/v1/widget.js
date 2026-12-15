"use strict";(()=>{var T=Object.defineProperty;var R=(t,e,n)=>e in t?T(t,e,{enumerable:!0,configurable:!0,writable:!0,value:n}):t[e]=n;var a=(t,e,n)=>R(t,typeof e!="symbol"?e+"":e,n);var x={tr:{open:"Sohbeti aç",close:"Sohbeti kapat",frameTitle:"Sohbet asistanı"},en:{open:"Open chat",close:"Close chat",frameTitle:"Chat assistant"}};function g(...t){for(let e of t){let n=(e??"").trim().toLowerCase().split("-")[0];if(n==="tr"||n==="en")return n}return null}var m=`
:host {
  all: initial;
}
.jb-launcher {
  position: fixed;
  bottom: max(20px, env(safe-area-inset-bottom));
  z-index: 2147483000;
  width: 56px;
  height: 56px;
  border: 0;
  border-radius: 50%;
  padding: 0;
  margin: 0;
  background: var(--jb-primary, #1f4e79);
  color: var(--jb-on-primary, #ffffff);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.28);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.jb-right {
  right: max(20px, env(safe-area-inset-right));
}
.jb-left {
  left: max(20px, env(safe-area-inset-left));
}
.jb-launcher:focus-visible {
  outline: 3px solid var(--jb-primary, #1f4e79);
  outline-offset: 3px;
  box-shadow: 0 0 0 3px #ffffff;
}
.jb-launcher svg {
  width: 28px;
  height: 28px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.jb-frame {
  position: fixed;
  bottom: calc(max(20px, env(safe-area-inset-bottom)) + 68px);
  z-index: 2147483000;
  width: 400px;
  max-width: calc(100vw - 40px);
  height: 640px;
  max-height: calc(100vh - 120px);
  border: 0;
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 8px 30px rgba(0, 0, 0, 0.3);
  color-scheme: normal;
}
.jb-frame[hidden] {
  display: none;
}
/* Phones: the frame takes the screen above the button and never covers it, so the button's own
   close stays reachable even when the page could not link up and show its close button. */
@media (max-width: 480px) {
  .jb-frame {
    top: 0;
    right: 0;
    left: 0;
    bottom: calc(max(20px, env(safe-area-inset-bottom)) + 68px);
    width: 100%;
    max-width: none;
    /* An iframe is a replaced element: top + bottom alone leave it at its 150px default height. */
    height: calc(100% - max(20px, env(safe-area-inset-bottom)) - 68px);
    max-height: none;
    border-radius: 0;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .jb-launcher {
    transition: transform 0.15s ease;
  }
  .jb-launcher:hover {
    transform: scale(1.05);
  }
}
`;var L="justbot";function v(t){return{source:L,v:1,...t}}function d(t){if(typeof t!="string")return null;let e=t.trim();return e.length>0&&e.length<=1e3?e:null}function _(t){if(typeof t!="object"||t===null||Array.isArray(t))return null;let e=Object.getPrototypeOf(t);return e!==Object.prototype&&e!==null?null:Object.keys(t).sort()}function w(t,e){let n=_(t);if(!n||n.join()!==[...e].sort().join())return null;let r=t;return r.source===L&&r.v===1?r:null}function k(t){let e=w(t,["source","v","type"]);if(e?.type==="ready"||e?.type==="close")return{type:e.type};let n=w(t,["source","v","type","text"]);if(n?.type!=="taken")return null;let r=d(n.text);return r===null||r!==n.text?null:{type:"taken",text:r}}var P=/^wdg_[0-9A-Za-z]{22}$/,F=/^pk_(live|test)_[0-9A-Za-z]{28}$/,C=/^bot_[0-9A-Za-z]{22}$/,S=/^#[0-9A-Fa-f]{6}$/,I=new Set(["localhost","127.0.0.1","[::1]"]),D="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox",H="strict-origin-when-cross-origin";function N(t){let e;try{e=new URL(t)}catch{return null}return e.username||e.password?null:e.protocol==="https:"||e.protocol==="http:"&&I.has(e.hostname)?e.origin:null}function U(t){if(!t||t.localName!=="script"||t.namespaceURI!=="http://www.w3.org/1999/xhtml")return null;let e=t;if(!e.src)return null;let n=N(e.src),r=e.dataset.widget??"",l=e.dataset.key??"",o=e.dataset.bot??null;if(!n||!P.test(r)||!F.test(l)||o!==null&&!C.test(o))return null;let s=e.dataset.lang??null;return{chatOrigin:n,widgetId:r,key:l,botId:o,lang:s==="tr"||s==="en"?s:null}}function $(t){if(typeof t!="object"||t===null)return null;let e=t,{primary_color:n,on_primary:r,position:l,default_language:o}=e;return typeof n!="string"||!S.test(n)||typeof r!="string"||!S.test(r)||l!=="right"&&l!=="left"||o!=="tr"&&o!=="en"?null:{primary_color:n,on_primary:r,position:l,default_language:o}}function W(t,e){let n=new URL(`/w/${t.widgetId}`,t.chatOrigin);return e&&n.searchParams.set("lang",e),t.botId&&n.searchParams.set("bot",t.botId),n.hash=`k=${t.key}`,n.href}var O="http://www.w3.org/2000/svg",z=10,y=class{constructor(e,n,r,l){a(this,"win",e);a(this,"options",n);a(this,"theme",r);a(this,"shadow",l);a(this,"doc");a(this,"button");a(this,"t");a(this,"frame",null);a(this,"ready",!1);a(this,"pending",null);a(this,"opened",!1);a(this,"lang");a(this,"api",Object.freeze({open:()=>this.open(),close:()=>this.close(),ask:e=>this.ask(e)}));this.doc=e.document,this.lang=g(n.lang,this.doc.documentElement.lang);let o=e.navigator;this.t=x[g(this.lang,...o.languages??[],o.language,r.default_language)??"tr"],this.button=this.doc.createElement("button"),this.button.type="button",this.button.className=`jb-launcher jb-${r.position}`,this.button.style.setProperty("--jb-primary",r.primary_color),this.button.style.setProperty("--jb-on-primary",r.on_primary),this.button.addEventListener("click",()=>this.opened?this.close():this.open()),this.button.addEventListener("keydown",s=>{s.key==="Escape"&&this.opened&&this.close()}),l.append(this.button),this.drawButton(),e.addEventListener("message",s=>this.onMessage(s))}attach(){let e=this.shadow.host;e.isConnected||this.doc.documentElement.append(e)}open(){let e=this.frame??this.makeFrame();e.hidden=!1,this.opened=!0,this.drawButton(),e.focus()}close(){!this.opened||!this.frame||(this.frame.hidden=!0,this.opened=!1,this.drawButton(),this.button.focus())}ask(e){let n=d(e);return n===null?!1:(this.pending=n,this.open(),this.flush(),!0)}makeFrame(){let e=this.doc.createElement("iframe");return e.className=`jb-frame jb-${this.theme.position}`,e.id="jb-frame",e.title=this.t.frameTitle,e.setAttribute("sandbox",D),e.setAttribute("referrerpolicy",H),e.setAttribute("allow",""),e.src=W(this.options,this.lang),this.button.setAttribute("aria-controls",e.id),this.shadow.append(e),this.frame=e,e}onMessage(e){if(!this.frame||e.source!==this.frame.contentWindow||e.origin!==this.options.chatOrigin)return;let n=k(e.data);n&&(n.type==="ready"?(this.ready=!0,this.post({type:"init"}),this.flush()):n.type==="taken"?n.text===this.pending&&(this.pending=null):this.close())}flush(){!this.ready||this.pending===null||this.post({type:"ask",text:this.pending})}post(e){this.frame?.contentWindow?.postMessage(v(e),this.options.chatOrigin)}drawButton(){this.button.setAttribute("aria-expanded",String(this.opened)),this.button.setAttribute("aria-label",this.opened?this.t.close:this.t.open);let e=this.doc.createElementNS(O,"svg");e.setAttribute("viewBox","0 0 24 24"),e.setAttribute("aria-hidden","true"),e.setAttribute("focusable","false");let n=this.doc.createElementNS(O,"path");n.setAttribute("d",this.opened?"M6 6l12 12M18 6L6 18":"M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"),e.append(n),this.button.replaceChildren(e)}};function B(t,e,n){let r=t.document,o=r.createElement("justbot-launcher").attachShadow({mode:"closed"}),s=t.CSSStyleSheet;if("adoptedStyleSheets"in o&&typeof s=="function"&&"replaceSync"in s.prototype){let u=new s;u.replaceSync(m),o.adoptedStyleSheets=[u]}else{let u=r.createElement("style");u.textContent=m,o.append(u)}let c=new y(t,e,n,o);return c.attach(),c}var V={primary_color:"#1F4E79",on_primary:"#FFFFFF",position:"right",default_language:"tr"};async function G(t,e){try{let n=await t(`${e.chatOrigin}/widget/v1/config/${e.widgetId}`,{method:"GET",mode:"cors",credentials:"omit",cache:"default",referrerPolicy:"strict-origin-when-cross-origin"});return n.ok?$(await n.json()):n.status===429||n.status===503?V:null}catch{return null}}var E=Symbol.for("justbot.loader.retry");async function j(t,e,n){let r=Object.getOwnPropertyDescriptor(t,"Justbot");if(r!==void 0){let i=typeof r.value=="object"&&r.value!==null?r.value[E]:void 0;return typeof i=="function"?i(n):null}let l=U(e);if(!l)return null;let o=[],s=null,c=null,u=i=>{s?i(s):o.length<z&&o.push(i)},A=async i=>{let p=await G(i,l);if(!p)return null;t.document.readyState==="loading"&&await new Promise(f=>t.document.addEventListener("DOMContentLoaded",()=>f(),{once:!0}));let h=B(t,l,p);s=h;for(let f of o.splice(0))f(h);return h},b=i=>s?(s.attach(),Promise.resolve(s)):(c??(c=A(i).finally(()=>{c=null})),c),M=Object.freeze({open:()=>u(i=>i.open()),close:()=>u(i=>i.close()),ask:i=>d(i)===null?!1:(u(p=>{p.ask(i)}),!0),[E]:b});return Object.defineProperty(t,"Justbot",{value:M,writable:!1,enumerable:!1,configurable:!1}),b(n)}j(window,document.currentScript,(t,e)=>window.fetch(t,e));})();
