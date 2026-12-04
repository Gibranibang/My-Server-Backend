# Analisis Arsitektur Stabilitas Konektivitas SMB pada Zima Client (`v2.3.5`) vs Standar Industri & MyServer

**Tanggal Analisis:** 2026-11-22  
**Sumber Primer:** Inspeksi langsung bundel [zima-client-v2.3.5-extracted](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted) (`package.json`, `out/main/index.jsc`, `out/preload/index.js`, `out/renderer/assets/*.js`, `node_modules/@icewhale/*`) dan [zima-client v2.3.5/resources/easytier](file:///data/home/workspace/Antigravity/Referensi/zima-client%20v2.3.5/resources/easytier)  
**Pembanding:** [smb_mount_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py), [myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py), dan [smb_manager.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py)

---

## Ringkasan Eksekutif

Protokol SMB (*Server Message Block*) dirancang awalnya untuk jaringan LAN berlatensi sangat rendah (`< 1–5 ms`). Di sisi klien desktop (khususnya Windows `mrxsmb.sys` / MPR dan File Explorer yang menjalankan I/O shell secara sinkron pada UI thread), sedikit saja perubahan rute, IP yang mati diam-diam (*blackhole*), konflik sesi kredensial (`Error 1219`), atau salah klasifikasi kongesti tunnel VPN akan memicu *freeze* **20–60 detik ("Not Responding")** hingga putusnya mount drive.

Dari pembacaan mendalam terhadap **Zima Client v2.3.5** (beserta API ZimaOS di `@icewhale/*`), terlihat bahwa IceWhale **tidak** hanya mengandalkan perintah `net use` atau retry buta. Mereka membangun **arsitektur 5 lapisan** yang memisahkan deteksi jaringan, proteksi transfer, penyembuhan sesi SMB, dan koordinasi server secara deterministik.

---

## 1. Arsitektur 5 Lapisan Stabilitas SMB pada Zima Client v2.3.5

### Lapisan 1: Multi-Path Priority & Debounced `NetworkInterfaceWatcher`
Di modul renderer ([connection-D5rBOR43.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/connection-D5rBOR43.js#L100-L128)) dan main process ([out/main/index.jsc](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/main/index.jsc)):
- **Hirarki Jalur Fisik Eksplisit:** Zima Client memprioritaskan jalur ber-bandwidth tinggi & latensi rendah sebelum jalur remote: `thunderbolt` -> `ethernet` -> `wifi` -> `remote` (EasyTier / ZeroTier).
- **Filtering Adapter Virtual pada Watcher:** `NetworkInterfaceWatcher` memindai antarmuka dengan *polling + debounce* (`pollIntervalMs`, `debounceMs`) sambil mengecualikan adapter virtual agar perubahan interface VM/VPN lokal tidak memicu *route flapping*:
  ```text
  vethernet|virtual|vmware|hyper-v|loopback|teredo|isatap|npcap|tunnel|docker|wsl
  ```
- **Manfaat ke SMB:** SMB selalu diarahkan ke jalur tercepat yang benar-benar hidup (Thunderbolt/LAN lebih dulu, bukan tunnel WAN saat berada di rumah/kantor) dan tidak sering memutus-menyambung drive akibat noise adapter virtual.

---

### Lapisan 2: `Connection Monitor`, Traffic-Aware Hysteresis, & `SwitchAwareAgent`
Mekanisme paling penting di balik kestabilan konektivitas Zima Client berada pada `[Connection Monitor]` dan `[Connection Recovery]` di [out/main/index.jsc](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/main/index.jsc):
1. **Single-Flight & Debounce Check:** Pemeriksaan koneksi berjalan tunggal (`Reusing the running connection check`) dan memakai jendela debounce (`Skip immediate check due to debounce window`) agar burst event OS online/offline tidak menumpuk probe.
2. **Generation/Context Fencing:** Setiap hasil probe dicek terhadap konteks koneksi terkini (`Ignoring stale connection check after connection context changed`, `Ignoring stale EasyTier traffic check after connection context changed`). Hasil probe yang terlambat datang dari jalur lama **diabaikan**, sehingga tidak pernah merusak jalur baru.
3. **Active-Transfer Path Freeze:**
   > `[Connection Monitor] Backup transfer is active; preserving the current connection path.`  
   Ketika `ZimaBackup` sedang mentransfer data (`hasActiveTransfer`), monitor jalur **dilarang** memindahkan rute atau membongkar jalur aktif secara tiba-tiba.
4. **Traffic-Aware Congestion Guard pada EasyTier (Kunci Anti-Putus Palsu):**  
   Saat HTTP probe ke server gagal/timeout melalui tunnel EasyTier, Zima Client **tidak** langsung menganggap tunnel mati dan me-restart EasyTier atau unmount SMB:
   - Jika tabel peer/traffic EasyTier menunjukkan trafik sedang mengalir (`observed-through-easytier-peer-table`):
     > `[Connection Monitor] HTTP probe failed while EasyTier tunnel traffic is active; keeping the current path.`
   - Jika tidak ada trafik tetapi peer EasyTier masih berstatus terhubung:
     > `[Connection Recovery] Path probe failed but easytier peer is still connected; treating as congestion, keeping the tunnel`
   - Hanya jika peer benar-benar hilang dari tabel peer (`EasyTier peer is gone; rebuilding the tunnel`) **dan** internet lokal aktif (`Internet is offline; delaying remote recovery`), barulah tunnel di-rebuild dan retry dijadwalkan bertahap (`RETRY_DELAYS` / `baseDelay`).
5. **`SwitchAwareHttpAgent` / `SwitchAwareHttpsAgent`:**  
   Memakai `beginSwitch`, `holdCapMs`, `commitSwitch`, dan `abortSwitch` untuk menahan sementara request HTTP baru selama perpindahan rute berlangsung, sehingga kontrol API dan sinkronisasi share tidak mengalami socket reset di tengah transisi.

---

### Lapisan 3: Orkestrasi Tunnel P2P (EasyTier & ZeroTier) yang Deterministik
Pada [run-easytier.sh](file:///data/home/workspace/Antigravity/Referensi/zima-client%20v2.3.5/resources/easytier/run-easytier.sh) dan modul EasyTier di [out/main/index.jsc](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/main/index.jsc):
- **Serialized `operationQueue` & Orphan Cleanup:** Start/stop/restart daemon diantrekan serial dan proses daemon yatim dari sesi crash sebelumnya dibersihkan dulu (`Killing orphaned daemon from a previous session`).
- **Atomic Args Comparison:** Di macOS ([run-easytier.sh](file:///data/home/workspace/Antigravity/Referensi/zima-client%20v2.3.5/resources/easytier/run-easytier.sh#L37-L53)), wrapper membandingkan isi string `easytier.args` secara utuh (bukan checksum terpisah) guna menghindari race condition restart berulang.
- **Discovery Peer Regional & Protocol Demotion:** Mengambil seleksi relay regional dari `/api/v2/peers/discovery/client-networks/.../peer-selections` dengan `EasyTierDiscoveryCache` (jika planet discovery gagal, tetap memakai cache terakhir atau fallback regional), menurunkan peringkat protokol bermasalah (`MAX_PROTOCOL_DEMOTIONS`, `PEER_PROTOCOL_CLASSES`), serta menyediakan fallback `--disable-p2p` (relay stabil) saat hole-punching P2P gagal.
- **Recovery atas Konflik IP / Registrasi Usang:** Mendeteksi kondisi `ipv4_conflict`, `stale_registration`, `rpc_unreachable`, dan memicu `Force restarting daemon to re-register the local IPv4`.

---

### Lapisan 4: Siklus Hidup Mount, `SmbMountCache`, `SmbUnmountCoordinator`, & Write Probe
Di [AutoSmbMount-C111Az9z.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/AutoSmbMount-C111Az9z.js), [Main-RWf-S0vG.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/Main-RWf-S0vG.js#L420-L457), dan [out/main/index.jsc](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/main/index.jsc):
1. **Explicit Auth & Path Gate:** Auto-mount SMB tidak dijalankan sebelum user terautentikasi penuh dan jalur koneksi valid tersedia (`Skip auto Samba mount until explicit authentication`).
2. **Per-Device Mount Scopes (`autoSambaMountByDevice`):** Konfigurasi share yang di-mount dan `quickOpen` disimpan terpisah per `deviceHash`, mencegah bentrok saat berpindah antar-NAS.
3. **Single-Flight Lock + Failure Cooldown:**
   - `sambaMountPromise` & `sambaMountChecking` mencegah dua siklus auto-mount berjalan paralel.
   - `SAMBA_MOUNT_FAILURE_COOLDOWN` (`lastSambaMountFailureAt`) mencegah spam `net use` gagal berulang-ulang ke Windows Redirector, dan di-reset lewat `resetSambaMountCooldown` ketika koneksi pulih.
4. **`SmbMountCache` Periodik Terhadap Tabel Mount OS Nyata:**
   - Di Windows: menjalankan PowerShell `[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-SmbMapping | Select-Object LocalPath, RemotePath | ConvertTo-Json` dengan fallback otomatis ke parsing output `net use` (`chcp 65001 >nul && net use`) jika `Get-SmbMapping` gagal/tidak tersedia.
   - Di macOS: menyinkronkan dari mount table `(smbfs` (`syncMacSmbMountState`).
   - Saat berpindah rute atau perangkat, Zima Client menjalankan `Unmounting shares from other connections` (`stale-unmount`, `path-switch`) agar tidak ada drive yatim tertinggal mengarah ke IP lama.
5. **`SmbUnmountCoordinator` yang Cerdas:**
   - Melakukan `live-table-scan` terlebih dahulu: jika volume memang tidak ter-mount, langsung dilewati (`not-mounted-skip`).
   - Di macOS, menggunakan `/usr/sbin/diskutil` dan hanya menaikkan ke `force` unmount jika volume ditahan Finder (`busy|in use` -> `Volume held by Finder, force unmounting`).
6. **Liveness Write Probe & Verifikasi Share Sebelum Membuka Explorer (`smb:probeMountWrite`):**
   - Pada [`openQuickAccessFolder`](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/Main-RWf-S0vG.js#L420-L457), sebelum membuka Explorer/Finder, Zima Client memanggil `smb:probeMountWrite` (menulis & menghapus berkas probe `/.zima-write-probe-*` dengan batas timeout `write probe timed out`) dan memastikan mountpoint tidak mengarah ke share lain (`[OpenLocalPath] Mountpoint maps to an unexpected share`).
   - Bila probe gagal/tidak `healthy`, Zima Client **otomatis meng-unmount drive macet tersebut**, lalu melakukan remount bersih via `samba:openSmbSharePath`.

---

### Lapisan 5: Eksekusi Mount OS Native, Recovery Error 1219, & Kontrak Server ZimaOS
- **Windows Credential & Mapping Sequence:**
  1. Validasi ketat host/share/username (`isSafeSmbHost`, `isValidSmbShareName`, `isValidSmbUsername`).
  2. Simpan kredensial ke Windows Credential Manager via `cmdkey.exe /delete:` -> `cmdkey.exe /add: ... /user: ... /pass:`.
  3. Mount dengan `net.exe` memakai `/persistent:no` (agar Windows tidak menyimpan drive mati permanen saat boot/offline yang membuat Explorer macet saat startup!).
  4. Verifikasi pasca-mount (`NET USE verification`).
- **Multi-Stage Recovery Error `1219` / `1326` / `1385` / `5`:**  
  Regex `classifySmbMountError` mendeteksi `\b(?:1219|1326|1385)\b|(?:system error|error|code)\s*[:(]?5\b|multiple connections|logon failure`. Saat `1219` terjadi:
  1. Enumerasi seluruh sesi `NET USE` ke host target -> hapus sesi satu per satu + fallback delete berbasis host -> hapus `cmdkey` -> retry mount.
  2. Jika perintah mount awal gagal, Zima Client mencoba sintaks alternatif (`NET USE <drive> <unc> <pass> /USER:<user> /P:NO`), dan jika sintaks alternatif juga terkena `1219`, ia mengulang cleanup + retry sekali lagi.
- **Explorer Shell Refresh Non-Blocking:** Menggunakan `rundll32.exe shell32.dll,SHChangeNotify` (`0x8000000` / `0x1000`) serta `SendMessageTimeout(0xFFFF, 0x001A, ..., "Environment", 0x0002, 5000)` agar shell ter-refresh tanpa deadlock.
- **macOS Native Helper:** Memakai helper `resources/deps/smb/darwin/zima-smb` (`mount_smbfs`) + `diskutil`.
- **Kontrak Server-Side ZimaOS (`@icewhale/icewhale-files-openapi` & `zimaos-userservice-openapi`):** ZimaOS menyediakan API eksplisit `/share`, `/share/samba`, `/share/samba/features`, dan `/samba/user` sehingga daftar share dan akun Samba server selalu sinkron dengan klien.

---

## 2. Perbandingan: Zima Client v2.3.5 vs MyServer (Desktop + Backend v1.4.8)

| Aspek Stabilitas SMB | Zima Client v2.3.5 | Kondisi MyServer Saat Ini | Celah yang Masih Perlu Disempurnakan |
|---|---|---|---|
| **Samba Server Tuning** | Dikelola oleh ZimaOS host `smbd` | Backend v1.4.7–v1.4.8 ([smb_manager.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L688-L754)) sudah unggul: `TCP_NODELAY`, `deadtime = 0`, `kernel oplocks = no`, `smb2 leases = no`, TDB lock/cache di `/dev/shm`, dan share tuning khusus FUSE (`posix locking = no`, `use sendfile = no`, `aio = 0`) | Tambah `smbd` foreground/watchdog auto-restart, cegah orphan `pid: host`, deteksi otomatis disk baru di `/app/storage`, tambah `wide links = no` & opsi `SMB3` encryption |
| **Status & Share Sync Server** | API ZimaOS `/share/samba` + `/share` | Polling REST `/api/v1/smb/status` & `/api/v1/storage/disks` memanggil `nsenter` di balik `_SMB_SYNC_LOCK` | Ganti polling 3 detik dengan event push (WebSocket/SSE) dan pisahkan pembacaan status agar tidak memblokir lock `nsenter` |
| **Hysteresis Tunnel EasyTier** | Membedakan **kongesti** (trafik tunnel aktif / peer hidup) vs **tunnel mati** (`observed-through-easytier-peer-table`) | Belum mengecek apakah trafik tunnel aktif sebelum menilai rute bermasalah | Adopsi cek traffic/peer table EasyTier agar transfer file besar di SMB tidak memicu false-disconnect |
| **Proteksi Transfer Aktif & Route Switch** | Membekukan path switch saat transfer backup aktif (`Backup transfer is active`), dan unmount stale drive saat rute berubah | `update_route_resolver_loop` / `soft_mode` berhati-hati agar tidak membongkar drive sehat, namun belum ada *active-transfer lock* khusus maupun *targeted stale-host unmount* saat auto-route pindah | Tambah lock transfer aktif + *targeted unmount* hanya untuk host IP rute lama ketika jalur benar-benar berpindah |
| **Verifikasi Mount Nyata** | `Get-SmbMapping` + `smb:probeMountWrite` (`/.zima-write-probe-*`) + cek `unexpected share` sebelum buka Explorer | Preflight TCP port 445 (< 0.8s) dan `QueryDosDeviceW` cleanup drive yatim `1203` di [smb_mount_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py#L231-L272,L1765-L1805) (sangat bagus untuk mencegah hang) | Tambah bounded stat/read-probe berbatas waktu pada drive letter sebelum `os.startfile` dan *unexpected-share check* (pastikan `Z:` tidak menunjuk IP/share server lain) |
| **Cooldown & Single-Flight Mount** | `sambaMountPromise` + `SAMBA_MOUNT_FAILURE_COOLDOWN` | Ada lock pipeline di `myserver_core_service.py` | Tambah cooldown kegagalan mount per-server agar error kredensial/jaringan tidak memicu loop retry agresif |
| **Refresh Explorer** | `SHChangeNotify` + `SendMessageTimeout` | Sudah diperbaiki ke targeted `SHCNE_DRIVEADD` / `SHCNE_DRIVEREMOVED` per huruf drive (lebih hemat dibanding `SHCNE_ASSOCCHANGED`) | Pertahankan targeted `SHCNE_DRIVEADD`/`SHCNE_DRIVEREMOVED` |
| **Error 1219 Mitigation** | Cleanup `NET USE` + `cmdkey` + retry sintaks alternatif | Cleanup `NET USE` + `cmdkey` + fallback alias NetBIOS/LAN IP ([smb_mount_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py#L1406-L1498)) | Pertahankan tanpa mengaktifkan alias DNS publik (`nip.io`/`sslip.io`) secara default |

---

## 3. Kesimpulan & Rekomendasi Terarah untuk Backend & Ekosistem SMB MyServer

Jika ingin menaikkan stabilitas SMB MyServer hingga setara **Zima Client v2.3.5 + Standar Industri SMB**:

1. **Pada Sisi Backend ([app/services/smb_manager.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py), [app/routers/smb.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/smb.py)):**
   - **Supervisi `smbd` Anti-Orphan & Auto-Heal:** Hindari `smbd -D` yatim pada container `pid: host` (gunakan foreground supervised `smbd -F --no-process-group` dan pastikan `exec uvicorn` + shutdown hook memulihkan atau menutup port 445 secara deterministik; nyalakan watchdog jika `smbd` crash saat mode `backend`).
   - **Auto-Sync Share Dinamis:** Tambahkan background watcher ringan pada `/app/storage` (cek perubahan nama direktori/mount setiap beberapa detik atau `inotify`) -> regenerasi `smb.conf` hanya bila berubah -> reload `smbcontrol` tanpa memutus sesi aktif.
   - **Hilangkan `nsenter` Berulang pada Polling:** Pisahkan endpoint ringan atau dorong status SMB & daftar disk melalui WebSocket/SSE saat berubah saja (bukan `nsenter` + `disk_usage` setiap 3 detik).
   - **Hardening Konfigurasi Samba:** Tambahkan `wide links = no`, `allow insecure wide links = no`, `server max protocol = SMB3`, serta evaluasi `vfs objects = fruit streams_xattr` apabila klien macOS mulai didukung.

2. **Pada Sisi Klien Desktop (Adopsi Pola Terbaik Zima Client v2.3.5):**
   - Implementasikan **traffic-aware EasyTier hysteresis** (cek byte tx/rx peer table sebelum menyatakan tunnel mati selama transfer SMB berat).
   - Implementasikan **targeted stale-host unmount** saat `active_connection` otomatis berpindah antara LAN dan EasyTier/ZeroTier (kecuali saat ada transfer aktif).
   - Tambahkan **bounded drive health probe + share verification** (timeout singkat) dan **failure cooldown** untuk mencegah retry mount berulang pada jaringan bermasalah.
