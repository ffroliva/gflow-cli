document.querySelectorAll('button.chip[data-tag]').forEach(function(b){
  b.onclick=function(){
    document.querySelectorAll('button.chip[data-tag]').forEach(function(x){x.setAttribute('aria-pressed',x===b)});
    var t=b.dataset.tag;
    document.querySelectorAll('.rcard[data-tags]').forEach(function(c){
      c.hidden = t!=='all' && c.dataset.tags.split(' ').indexOf(t)<0; });
  };
});
