// PETRA: páginas con red primero (copia para usar sin conexión); imágenes y librerías desde la copia y se refrescan
var V='petra-v1',OFF='/sin-conexion.html';
self.addEventListener('install',function(e){e.waitUntil(caches.open(V).then(function(c){return c.addAll([OFF,'/img/logo-h.webp'])}).then(function(){return self.skipWaiting()}))});
self.addEventListener('activate',function(e){e.waitUntil(caches.keys().then(function(k){return Promise.all(k.filter(function(x){return x.indexOf(V)!=0}).map(function(x){return caches.delete(x)}))}).then(function(){return self.clients.claim()}))});
function recorta(c,max){c.keys().then(function(k){if(k.length>max)c.delete(k[0]).then(function(){recorta(c,max)})})}
self.addEventListener('fetch',function(e){var r=e.request,u=new URL(r.url);if(r.method!='GET'||u.origin!=location.origin)return;
 if(r.mode=='navigate'){e.respondWith(fetch(r).then(function(res){if(res.ok){var cp=res.clone();caches.open(V+'-p').then(function(c){c.put(r,cp);recorta(c,40)})}return res}).catch(function(){return caches.match(r).then(function(m){return m||caches.match(OFF)})}));return}
 if(/^[/](img|vendor)[/]/.test(u.pathname)){e.respondWith(caches.open(V+'-i').then(function(c){return c.match(r).then(function(m){var red=fetch(r).then(function(res){if(res.ok){c.put(r,res.clone());recorta(c,200)}return res}).catch(function(){return m});return m||red})}));}
});
