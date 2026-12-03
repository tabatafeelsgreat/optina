/* Лавка: клик по фото товара увеличивает его; клик, прокрутка или Esc закрывают. */
(function(){
  var shop=document.querySelector('#shop .shop'); if(!shop) return;
  var box=null;
  function close(){ if(!box) return; box.classList.remove('on'); var b=box; box=null; setTimeout(function(){b.remove()},180);
    window.removeEventListener('scroll',close); window.removeEventListener('wheel',close); window.removeEventListener('touchmove',close); document.removeEventListener('keydown',key); }
  function key(e){ if(e.key==='Escape') close(); }
  shop.addEventListener('click',function(e){
    var img=e.target.closest('.item img'); if(!img) return;
    e.preventDefault(); close();
    box=document.createElement('div'); box.className='zoom'; box.setAttribute('role','dialog'); box.setAttribute('aria-label',img.alt||'');
    var big=document.createElement('img'); big.src=img.currentSrc||img.src; big.alt=img.alt||''; box.appendChild(big);
    box.addEventListener('click',close); document.body.appendChild(box);
    requestAnimationFrame(function(){ if(box) box.classList.add('on') });
    window.addEventListener('scroll',close,{passive:true}); window.addEventListener('wheel',close,{passive:true}); window.addEventListener('touchmove',close,{passive:true}); document.addEventListener('keydown',key);
  });
})();
