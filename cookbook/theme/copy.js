document.querySelectorAll('.copy').forEach(function(b){
  var st=document.getElementById('copy-status');
  var label=b.textContent, say=function(t){ b.textContent=t; st.textContent=t; setTimeout(function(){b.textContent=label; st.textContent=''},1400); };
  b.onclick=function(){ navigator.clipboard
    ? navigator.clipboard.writeText(b.dataset.cmd).then(function(){say('Copied')},function(){say('Copy failed')})
    : say('Copy failed'); };
});
document.querySelectorAll('.player').forEach(function(p){
  var v=p.querySelector('video'), b=p.querySelector('.big-play');
  v.controls=false; b.hidden=false;
  b.onclick=function(){ p.classList.add('started'); v.controls=true; v.play(); v.focus(); };
  v.onclick=function(){ if(!p.classList.contains('started')) b.onclick(); };
});
