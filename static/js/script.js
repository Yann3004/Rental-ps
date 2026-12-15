// Konfirmasi sebelum aksi berbahaya (form dengan atribut data-confirm)
document.querySelectorAll("form[data-confirm]").forEach(function (form) {
  form.addEventListener("submit", function (e) {
    if (!window.confirm(form.dataset.confirm)) e.preventDefault();
  });
});

// Halaman transaksi: sembunyikan isian pelanggan baru & hitung estimasi biaya
(function () {
  var pelanggan = document.getElementById("pelanggan_id");
  var ps = document.getElementById("ps_id");
  var durasi = document.getElementById("durasi");
  var estimasi = document.getElementById("estimasi");
  if (!pelanggan || !ps || !durasi || !estimasi) return;

  function rupiah(n) {
    return "Rp" + String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  }
  function update() {
    var baru = pelanggan.value === "baru";
    document.querySelectorAll(".baru").forEach(function (el) {
      el.style.display = baru ? "" : "none";
    });
    var opt = ps.options[ps.selectedIndex];
    var tarif = opt ? parseInt(opt.dataset.tarif, 10) : NaN;
    var jam = parseInt(durasi.value, 10);
    estimasi.textContent = (tarif && jam) ? rupiah(tarif * jam) : "-";
  }
  [pelanggan, ps, durasi].forEach(function (el) {
    el.addEventListener("input", update);
  });
  update();
})();

// Bungkus setiap tabel agar bisa digeser ke samping di layar kecil
document.querySelectorAll("table").forEach(function (table) {
  if (table.parentNode.classList.contains("table-wrap")) return;
  var wrap = document.createElement("div");
  wrap.className = "table-wrap";
  table.parentNode.insertBefore(wrap, table);
  wrap.appendChild(table);
});

// Halaman login: tab peran mengisi username, tombol tampil/sembunyi password
(function () {
  var user = document.getElementById("username");
  var pass = document.getElementById("password");

  document.querySelectorAll(".role-tab").forEach(function (tab) {
    tab.addEventListener("click", function () {
      document.querySelectorAll(".role-tab").forEach(function (t) {
        t.classList.toggle("aktif", t === tab);
      });
      if (user) user.value = tab.dataset.user;
      if (pass) pass.focus();
    });
  });

  var eye = document.querySelector("[data-toggle-pass]");
  if (eye && pass) {
    eye.addEventListener("click", function () {
      var tampil = pass.type === "password";
      pass.type = tampil ? "text" : "password";
      eye.classList.toggle("tampil", tampil);
    });
  }
})();

// Menu pengguna di header: tutup saat klik di luar
document.addEventListener("click", function (e) {
  document.querySelectorAll("details.user-menu[open]").forEach(function (d) {
    if (!d.contains(e.target)) d.removeAttribute("open");
  });
});
