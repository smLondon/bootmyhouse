/* Which dashboard this screen should show now (core/views.py, /api/view): the kitchen's Fire
   tablet takes turns between the normal dashboard, the sports news and Teletext. Loaded by
   /ssn and /teletext; the normal dashboard has the same in App.svelte.

   A page the rotation sent carries ?view=1. One opened any other way (a tap, the remote) is a
   pick by hand, and stays until its slot ends: remembered here, so a kiosk reload of / comes
   back to it. Not while a match sent it (?match=1) or an alarm or athaan took the screen.
   (Old-style JavaScript: the Fire tablet's browser.) */
(function () {
  var HAND = 'view-hand';
  var here = location.pathname.replace(/\/+$/, '') || '/';
  var q = location.search;
  var sent = /[?&]view=1\b/.test(q);
  var first = true;

  function hand() {
    try { return JSON.parse(localStorage.getItem(HAND) || 'null'); } catch (e) { return null; }
  }
  function go(path) {
    location.replace(path === '/' ? '/?view=1' : path + '?view=1&back=' + encodeURIComponent('/?hand=1'));
  }
  function look() {
    var x = new XMLHttpRequest();
    x.open('GET', '/api/view', true);
    x.onload = function () {
      var r;
      try { r = JSON.parse(x.responseText); } catch (e) { return; }
      try { if (r && r.rotates) localStorage.setItem('view-rotates', '1'); else localStorage.removeItem('view-rotates'); } catch (e) {}
      if (!r || !r.rotates) return;
      // The athaan's card or the alarm: only the normal dashboard shows them; it comes back here after
      if (r.takeover) {
        var was = null;
        try { was = localStorage.getItem('ssn-takeover'); } catch (e) {}
        if (was !== r.takeover.id) {
          try { localStorage.setItem('ssn-takeover', r.takeover.id); } catch (e) {}
          return location.replace('/?after=' + encodeURIComponent(location.pathname + location.search));
        }
      }
      if (first) {
        first = false;
        // Opened by hand here (not by the rotation, nor for a match): stays till this slot's over
        if (!sent && !/[?&]match=1\b/.test(q) && r.view !== here && r.why !== 'night') {
          try { localStorage.setItem(HAND, JSON.stringify({ path: here, slot: r.slot })); } catch (e) {}
        }
      }
      var h = hand();
      var want = h && h.slot === r.slot && r.why !== 'night' ? h.path : r.view;
      if (want !== here) go(want);
    };
    x.send();
  }
  window.viewLook = look;
  setTimeout(look, 3000);
  setInterval(look, 30000);
})();
