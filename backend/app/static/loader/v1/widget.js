"use strict";(()=>{var O=Object.defineProperty;var E=(t,e,n)=>e in t?O(t,e,{enumerable:!0,configurable:!0,writable:!0,value:n}):t[e]=n;var a=(t,e,n)=>E(t,typeof e!="symbol"?e+"":e,n);var m={tr:{open:"Sohbeti aç",close:"Sohbeti kapat",frameTitle:"Sohbet asistanı"},en:{open:"Open chat",close:"Close chat",frameTitle:"Chat assistant"}};function h(...t){for(let e of t){let n=(e??"").trim().toLowerCase().split("-")[0];if(n==="tr"||n==="en")return n}return null}var f=`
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
`;var y="justbot";function x(t){return{source:y,v:1,...t}}function c(t){if(typeof t!="string")return null;let e=t.trim();return e.length>0&&e.length<=1e3?e:null}function j(t){if(typeof t!="object"||t===null||Array.isArray(t))return null;let e=Object.getPrototypeOf(t);return e!==Object.prototype&&e!==null?null:Object.keys(t).sort()}function b(t,e){let n=j(t);if(!n||n.join()!==[...e].sort().join())return null;let r=t;return r.source===y&&r.v===1?r:null}function w(t){let e=b(t,["source","v","type"]);if(e?.type==="ready"||e?.type==="close")return{type:e.type};let n=b(t,["source","v","type","text"]);if(n?.type!=="taken")return null;let r=c(n.text);return r===null||r!==n.text?null:{type:"taken",text:r}}var M=/^wdg_[0-9A-Za-z]{22}$/,A=/^pk_(live|test)_[0-9A-Za-z]{28}$/,T=/^bot_[0-9A-Za-z]{22}$/,L=/^#[0-9A-Fa-f]{6}$/,_=new Set(["localhost","127.0.0.1","[::1]"]),R="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox",I="strict-origin-when-cross-origin";function P(t){let e;try{e=new URL(t)}catch{return null}return e.username||e.password?null:e.protocol==="https:"||e.protocol==="http:"&&_.has(e.hostname)?e.origin:null}function C(t){if(!t||t.localName!=="script"||t.namespaceURI!=="http://www.w3.org/1999/xhtml")return null;let e=t;if(!e.src)return null;let n=P(e.src),r=e.dataset.widget??"",s=e.dataset.key??"",o=e.dataset.bot??null;if(!n||!M.test(r)||!A.test(s)||o!==null&&!T.test(o))return null;let i=e.dataset.lang??null;return{chatOrigin:n,widgetId:r,key:s,botId:o,lang:i==="tr"||i==="en"?i:null}}function F(t){if(typeof t!="object"||t===null)return null;let e=t,{primary_color:n,on_primary:r,position:s,default_language:o}=e;return typeof n!="string"||!L.test(n)||typeof r!="string"||!L.test(r)||s!=="right"&&s!=="left"||o!=="tr"&&o!=="en"?null:{primary_color:n,on_primary:r,position:s,default_language:o}}function D(t,e){let n=new URL(`/w/${t.widgetId}`,t.chatOrigin);return e&&n.searchParams.set("lang",e),t.botId&&n.searchParams.set("bot",t.botId),n.hash=`k=${t.key}`,n.href}var v="http://www.w3.org/2000/svg",H=10,g=class{constructor(e,n,r,s){a(this,"win",e);a(this,"options",n);a(this,"theme",r);a(this,"shadow",s);a(this,"doc");a(this,"button");a(this,"t");a(this,"frame",null);a(this,"ready",!1);a(this,"pending",null);a(this,"opened",!1);a(this,"lang");a(this,"api",Object.freeze({open:()=>this.open(),close:()=>this.close(),ask:e=>this.ask(e)}));this.doc=e.document,this.lang=h(n.lang,this.doc.documentElement.lang);let o=e.navigator;this.t=m[h(this.lang,...o.languages??[],o.language,r.default_language)??"tr"],this.button=this.doc.createElement("button"),this.button.type="button",this.button.className=`jb-launcher jb-${r.position}`,this.button.style.setProperty("--jb-primary",r.primary_color),this.button.style.setProperty("--jb-on-primary",r.on_primary),this.button.addEventListener("click",()=>this.opened?this.close():this.open()),this.button.addEventListener("keydown",i=>{i.key==="Escape"&&this.opened&&this.close()}),s.append(this.button),this.drawButton(),e.addEventListener("message",i=>this.onMessage(i))}open(){let e=this.frame??this.makeFrame();e.hidden=!1,this.opened=!0,this.drawButton(),e.focus()}close(){!this.opened||!this.frame||(this.frame.hidden=!0,this.opened=!1,this.drawButton(),this.button.focus())}ask(e){let n=c(e);return n===null?!1:(this.pending=n,this.open(),this.flush(),!0)}makeFrame(){let e=this.doc.createElement("iframe");return e.className=`jb-frame jb-${this.theme.position}`,e.id="jb-frame",e.title=this.t.frameTitle,e.setAttribute("sandbox",R),e.setAttribute("referrerpolicy",I),e.setAttribute("allow",""),e.src=D(this.options,this.lang),this.button.setAttribute("aria-controls",e.id),this.shadow.append(e),this.frame=e,e}onMessage(e){if(!this.frame||e.source!==this.frame.contentWindow||e.origin!==this.options.chatOrigin)return;let n=w(e.data);n&&(n.type==="ready"?(this.ready=!0,this.post({type:"init"}),this.flush()):n.type==="taken"?n.text===this.pending&&(this.pending=null):this.close())}flush(){!this.ready||this.pending===null||this.post({type:"ask",text:this.pending})}post(e){this.frame?.contentWindow?.postMessage(x(e),this.options.chatOrigin)}drawButton(){this.button.setAttribute("aria-expanded",String(this.opened)),this.button.setAttribute("aria-label",this.opened?this.t.close:this.t.open);let e=this.doc.createElementNS(v,"svg");e.setAttribute("viewBox","0 0 24 24"),e.setAttribute("aria-hidden","true"),e.setAttribute("focusable","false");let n=this.doc.createElementNS(v,"path");n.setAttribute("d",this.opened?"M6 6l12 12M18 6L6 18":"M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"),e.append(n),this.button.replaceChildren(e)}};function N(t,e,n){let r=t.document,s=r.createElement("justbot-launcher"),o=s.attachShadow({mode:"closed"}),i=t.CSSStyleSheet;if("adoptedStyleSheets"in o&&typeof i=="function"&&"replaceSync"in i.prototype){let u=new i;u.replaceSync(f),o.adoptedStyleSheets=[u]}else{let u=r.createElement("style");u.textContent=f,o.append(u)}let p=new g(t,e,n,o);return r.body.append(s),p}var U={primary_color:"#1F4E79",on_primary:"#FFFFFF",position:"right",default_language:"tr"};async function $(t,e){try{let n=await t(`${e.chatOrigin}/widget/v1/config/${e.widgetId}`,{method:"GET",mode:"cors",credentials:"omit",cache:"default",referrerPolicy:"strict-origin-when-cross-origin"});return n.ok?F(await n.json()):n.status===429||n.status===503?U:null}catch{return null}}async function S(t,e,n){if(Object.getOwnPropertyDescriptor(t,"Justbot")!==void 0)return null;let r=C(e);if(!r)return null;let s=[],o=null,i=l=>{o?l(o):s.length<H&&s.push(l)},p=Object.freeze({open:()=>i(l=>l.open()),close:()=>i(l=>l.close()),ask:l=>c(l)===null?!1:(i(k=>{k.ask(l)}),!0)});Object.defineProperty(t,"Justbot",{value:p,writable:!1,enumerable:!1,configurable:!1});let u=await $(n,r);if(!u)return null;t.document.readyState==="loading"&&await new Promise(l=>t.document.addEventListener("DOMContentLoaded",()=>l(),{once:!0}));let d=N(t,r,u);o=d;for(let l of s.splice(0))l(d);return d}S(window,document.currentScript,(t,e)=>window.fetch(t,e));})();
