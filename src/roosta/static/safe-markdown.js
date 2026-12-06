const allowedTags=new Set([
  'A','BLOCKQUOTE','BR','CODE','DEL','EM','H1','H2','H3','H4','H5','H6','HR',
  'LI','OL','P','PRE','STRONG','TABLE','TBODY','TD','TH','THEAD','TR','UL'
]);
function safeMarkdown(source,paths,base="",from=""){
  if(typeof marked==='undefined'){
    const pre=document.createElement('pre');
    pre.textContent=String(source||'');
    return pre.outerHTML;
  }
  const template=document.createElement('template');
  template.innerHTML=marked.parse(String(source||''));
  [...template.content.querySelectorAll('*')].forEach(element=>{
    if(!allowedTags.has(element.tagName)){
      element.replaceWith(document.createTextNode(element.textContent||''));
      return;
    }
    const href=element.tagName==='A'?element.getAttribute('href'):null;
    [...element.attributes].forEach(attribute=>element.removeAttribute(attribute.name));
    if(element.tagName==='A'){
      if(!href) return;
      try{
        const destination=paths && relativeDocumentHref(href,paths,base,from);
        const url=new URL(destination||href,location.origin);
        if(!['http:','https:'].includes(url.protocol)) throw new Error('unsafe link');
        element.href=url.toString();
        if(url.origin!==location.origin || url.pathname!=='/document'){
          element.target='_blank';
          element.rel='noopener';
        }
      }catch(error){ element.removeAttribute('href'); }
    }
  });
  if(paths){
    const walker=document.createTreeWalker(template.content,NodeFilter.SHOW_TEXT);
    const nodes=[];
    while(walker.nextNode()){
      const node=walker.currentNode;
      if(node.data.includes('[[') && !node.parentElement?.closest('pre,code,a')) nodes.push(node);
    }
    nodes.forEach(node=>linkWikiText(node,paths,from));
  }
  return template.innerHTML;
}
// Obsidian [[target#heading|label]]: a bare project slug, a workspace path or a file stem anywhere.
function resolveWikilink(target,paths){
  const t=target.trim().replace(/\.md$/,'');
  return paths.find(p=>p===t+'.md')||paths.find(p=>p==='projects/'+t+'/README.md')||paths.find(p=>p.endsWith('/'+t+'.md'))||paths.find(p=>p.endsWith('/'+t+'/README.md'));
}
// Resolve ./x.md or ../x.md against the folder of the document being shown.
function resolveRelative(target,base){
  const parts=String(base||'').split('/').slice(0,-1);
  let decoded;
  try{decoded=decodeURIComponent(target);}catch(error){return '';}
  for(const part of decoded.split('/')){
    if(part==='..'){ if(!parts.length) return ''; parts.pop(); }
    else if(part&&part!=='.') parts.push(part);
  }
  return parts.join('/');
}
function documentLink(path,from,hash=''){
  return '/document?path='+encodeURIComponent(path)+(from?'&from='+encodeURIComponent(from):'')+hash;
}
function relativeDocumentHref(href,paths,base,from){
  const match=/^(?!\w+:|\/|#)([^?#]+\.md)(#.*)?$/i.exec(href);
  if(!match) return '';
  const path=resolveRelative(match[1],base);
  return paths.includes(path)?documentLink(path,from,match[2]):'';
}
function linkWikiText(node,paths,from){
  const pattern=/\[\[([^\]|#]+)(?:#([^\]|]*))?(?:\|([^\]]+))?\]\]/g;
  const parts=[];
  let end=0;
  for(const match of node.data.matchAll(pattern)){
    const [,target,heading,label]=match;
    parts.push(node.data.slice(end,match.index));
    const path=resolveWikilink(target,paths), text=(label||target).trim();
    if(path){
      const link=document.createElement('a');
      const slug=(heading||'').trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu,'').replace(/\s+/g,'-');
      link.href=documentLink(path,from,slug?'#'+encodeURIComponent(slug):'');
      link.textContent=text;
      parts.push(link);
    }else parts.push(text);
    end=match.index+match[0].length;
  }
  if(parts.length) node.replaceWith(...parts,node.data.slice(end));
}
