/* Hitung mundur sewa di denah. Aman untuk CSP: tanpa inline script/style. */
(function () {
    var root = document.getElementById("denah");
    if (!root) return;

    var dendaPerJam = parseInt(root.dataset.denda, 10) || 0;
    var offset = parseInt(root.dataset.now, 10) - Date.now();   // selaraskan dengan jam server
    var H = 3600000;
    var rupiah = function (n) { return "Rp" + Math.round(n).toLocaleString("id-ID"); };
    var dua = function (n) { return (n < 10 ? "0" : "") + n; };

    function format(ms) {
        var s = Math.floor(Math.abs(ms) / 1000);
        return dua(Math.floor(s / 3600)) + ":" + dua(Math.floor(s % 3600 / 60)) + ":" + dua(s % 60);
    }

    var petak = Array.prototype.slice.call(root.querySelectorAll(".petak[data-mulai]"));

    function tick() {
        var now = Date.now() + offset, totalDenda = 0;

        petak.forEach(function (el) {
            var mulai = +el.dataset.mulai, selesai = +el.dataset.selesai;
            var sisa = selesai - now;
            var telat = sisa < 0;
            var ring = el.querySelector(".ring");
            var waktu = el.querySelector("[data-waktu]");
            var d = el.querySelector("[data-denda-teks]");
            var chip = el.querySelector("[data-chip]");

            waktu.textContent = (telat ? "+" : "") + format(sisa);
            ring.style.setProperty("--p", telat ? 100 : Math.max(0, (1 - (now - mulai) / (selesai - mulai)) * 100));

            var denda = telat ? Math.ceil(-sisa / H) * dendaPerJam : 0;
            totalDenda += denda;
            d.textContent = denda ? "Denda " + rupiah(denda) : "";

            var s = telat ? "over" : "rent";
            if (el.dataset.s !== s) {
                el.dataset.s = s;
                chip.className = "chip c-" + s;
                chip.lastChild.textContent = telat ? "Lewat waktu" : "Disewa";
            }
        });

        var total = document.getElementById("denda-total");
        if (total) total.textContent = rupiah(totalDenda);
    }

    // Bar okupansi: lebar segmen mengikuti jumlah unit
    var r = document.querySelector(".ringkas");
    if (r) {
        [["ok", ".seg-ok"], ["rent", ".seg-rent"], ["maint", ".seg-maint"]].forEach(function (p) {
            var el = r.querySelector(p[1]);
            if (el) el.style.flex = (parseInt(r.dataset[p[0]], 10) || 0) + " 1 0";
        });
    }

    tick();
    setInterval(tick, 1000);
})();
