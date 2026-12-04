# Blueprint Pemilahan Fitur Zima Client & Rencana Perbaikan Backend + My-Server Desktop

**Tanggal Penyusunan:** 2026-11-22  
**Baseline Kode Saat Ini:** `MyServer Backend v1.4.8` & `My-Server Desktop v4.6.8 (Beta)`  
**Status Dokumen:** Master Blueprint Perbaikan Terkoordinasi (Backend ↔ Desktop)

---

## 0. Sumber Perbandingan & Referensi Audit

Dokumen ini disusun langsung dari hasil pembacaan dan verifikasi silang antar-dokumen serta kode sumber aktual berikut:

### A. Dokumen Audit & Analisis Internal (Hasil Sesi Ini)
1. [AUDIT_STABILITAS_BACKEND_v1.4.8.md](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docs/AUDIT_STABILITAS_BACKEND_v1.4.8.md) — Audit mendalam stabilitas aplikasi, konektivitas, jaringan, dan keamanan backend `v1.4.8`.
2. [ANALISIS_STABILITAS_SMB_ZIMA_CLIENT_v2.3.5.md](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docs/ANALISIS_STABILITAS_SMB_ZIMA_CLIENT_v2.3.5.md) — Analisis arsitektur 5 lapisan konektivitas & SMB pada Zima Client `v2.3.5`.

### B. Dokumen & Kode Sumber MyServer
1. [MyServer Backend README.md](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/README.md) & kode aktif `v1.4.8` ([app/](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app), [Dockerfile](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/Dockerfile), [docker-compose.yml](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docker-compose.yml), [dev_server.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/dev_server.py)).
2. [My-Server Desktop CHANGELOG.md](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/CHANGELOG.md) — Riwayat perbaikan `v4.5.5` s.d. `v4.6.8` (termasuk Phase 7 stabilitas SMB, EasyTier, dan cache disk).
3. [smb-lag-explorer-freeze.md](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/.planning/debug/smb-lag-explorer-freeze.md) — Diagnosis akar masalah historis SMB (pra-Phase 7, sebagai acuan hal-hal yang sudah diperbaiki di `v4.6.2–v4.6.8` vs celah tersisa).
4. Kode aktual Desktop `v4.6.8`: [myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py), [smb_mount_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py), dan [easytier_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/easytier_manager.py).

### C. Bundel Referensi Zima Client `v2.3.5`
1. Main process & logika SMB/Connection Monitor: [out/main/index.jsc](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/main/index.jsc).
2. Renderer UI & lifecycle quick-open: [Main-RWf-S0vG.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/Main-RWf-S0vG.js), [AutoSmbMount-C111Az9z.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/AutoSmbMount-C111Az9z.js), [connection-D5rBOR43.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/connection-D5rBOR43.js), [deviceConnect-BmfgnJDU.js](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/out/renderer/assets/deviceConnect-BmfgnJDU.js).
3. Wrapper daemon EasyTier: [run-easytier.sh](file:///data/home/workspace/Antigravity/Referensi/zima-client%20v2.3.5/resources/easytier/run-easytier.sh).
4. Kontrak API ZimaOS: [@icewhale/icewhale-files-openapi](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/node_modules/@icewhale/icewhale-files-openapi/dist/api.js) dan [@icewhale/zimaos-userservice-openapi](file:///data/home/workspace/Antigravity/Referensi/zima-client-v2.3.5-extracted/node_modules/@icewhale/zimaos-userservice-openapi/dist/api.js).

---

## 1. Pemilahan Adopsi Fitur Zima Client `v2.3.5`

Perlu dicatat bahwa beberapa mekanisme Zima Client **sudah lebih dahulu diimplementasikan (atau bahkan diungguli)** pada rilis My-Server Desktop `v4.6.2–v4.6.8` dan Backend `v1.4.4–v1.4.8` (seperti `WM_POWERBROADCAST`, `NotifyAddrChange`, `resolve_smb_host` LAN-first + cache 15 detik, `DEFAULT_RELAY_PEERS` UDP-first, `SHCNE_DRIVEADD`/`DRIVEREMOVED`, `QueryDosDeviceW` cleanup drive `1203`, `client-first teardown`, dan TDB `/dev/shm` + tuning Samba FUSE).

Berikut pemilahan tegas fitur Zima Client `v2.3.5` ke dalam 3 kategori:

### A. Wajib Diadopsi (*High ROI — Belum Ada di MyServer*)
| Fitur di Zima Client `v2.3.5` | Sumber di Zima Client | Alasan Layak Diadopsi |
|---|---|---|
| **EasyTier *Traffic-Aware Congestion Guard*** | `index.jsc` (`observed-through-easytier-peer-table`, `[Connection Monitor] HTTP probe failed while EasyTier tunnel traffic is active`) | Mencegah false-disconnect saat transfer SMB/backup berat membuat ping HTTP sementara melambat; sistem mengecek statistik traffic & status peer EasyTier dulu sebelum menyatakan tunnel mati. |
| **Active-Transfer Path Freeze** | `index.jsc` (`Backup transfer is active; preserving the current connection path`) | Mencegah auto-route switch memutus dan me-remount SMB saat pengguna sedang memindahkan/mem-backup file aktif. |
| **Generation / Context Fencing & Request Hold** | `index.jsc` (`Ignoring stale connection check`, `SwitchAwareHttpAgent` `beginSwitch`/`commitSwitch`) | Mencegah hasil probe jaringan lama menimpa status jalur baru dan mencegah request API fail saat transisi rute berlangsung. |
| **Mount Failure Cooldown Per-Server** | `index.jsc` (`SAMBA_MOUNT_FAILURE_COOLDOWN`, `lastSambaMountFailureAt`) | Mencegah badai retry `net.exe use` ke kernel Windows (`mrxsmb.sys`) ketika kredensial salah atau port 445 memang mati. |
| **`cmdkey.exe`-First Tanpa Password di Argumen CLI** | `index.jsc` (`cmdkey credential save`, `Executing alternative mount command`) | Menghindari paparan password plaintext di process command line pada percobaan mount utama; password di argv hanya dipakai saat fallback. |
| **Filter Adapter Virtual pada Deteksi Perubahan IP** | `index.jsc` (`vethernet\|virtual\|vmware\|hyper-v\|loopback\|teredo\|isatap\|npcap\|tunnel\|docker\|wsl`) | Mengurangi false-trigger *rebind* ketika adapter VM/Docker/Hyper-V lokal berubah IP. |

### B. Diadopsi dengan Adaptasi (*Context-Aware*)
| Fitur di Zima Client `v2.3.5` | Masalah jika Disalin Mentah | Bentuk Adaptasi yang Benar untuk MyServer |
|---|---|---|
| **`smb:probeMountWrite` (`/.zima-write-probe-*`)** | Menulis file dummy gagal pada share *read-only* dan memicu operasi write/rate-limit pada FUSE cloud (Google Drive). | Ganti menjadi **bounded read-only liveness check** (`os.scandir` / `os.stat` dengan timeout `< 0.8s`) + verifikasi target UNC aktual sebelum `os.startfile`. |
| **Opsi `--disable-p2p` EasyTier** | Memaksa semua trafik lewat relay jika dipakai default. | Gunakan hanya sebagai **fallback otomatis atau toggle UI** ketika koneksi P2P langsung berulang kali gagal pada NAT simetris ketat. |
| **Kontrak API `/share/samba` ZimaOS** | Zima Client mengandalkan polling REST ZimaOS. | Backend MyServer sudah punya `/api/v1/smb/shares` & `/api/v1/storage/disks`, cukup diperluas dengan **event push (WebSocket/SSE)** agar klien tak perlu polling setiap 3 detik. |

### C. Ditolak / Sudah Lebih Baik di MyServer
| Fitur di Zima Client `v2.3.5` | Alasan Ditolak / Status Keunggulan MyServer |
|---|---|
| **`rundll32 SHChangeNotify(0x8000000)` (`SHCNE_ASSOCCHANGED`)** | Terlalu berat (me-refresh asosiasi shell global Explorer). MyServer Desktop di [`_notify_windows_explorer_refresh`](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py#L191-L228) sudah lebih tepat memakai `SHCNE_DRIVEADD`/`SHCNE_DRIVEREMOVED` per huruf drive. |
| **Deteksi Mount Hanya via `Get-SmbMapping` + `net use`** | MyServer sudah punya [`_get_dos_lanman_target`](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py#L231-L250) (`QueryDosDeviceW`) yang mampu membersihkan drive yatim kernel Error `1203`. |
| **Polling UI Interval 1 Detik (`infosPollTimer` & `trafficPollTimer`)** | Boros IPC & koneksi di jalur WAN. Pertahankan interval adaptif dan ganti polling status berkala dengan push channel. |
| **Cloud Planet Discovery (`planet.net.icewhale.io`)** | Bertentangan dengan prinsip mandiri (zero third-party control plane) MyServer. |

---

## 2. Daftar Perbaikan yang Perlu Dikerjakan di Sisi Backend (`MyServer Backend v1.4.8+`)

Disusun berdasarkan tingkat urgensi dari hasil [AUDIT_STABILITAS_BACKEND_v1.4.8.md](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docs/AUDIT_STABILITAS_BACKEND_v1.4.8.md):

### Wave 1 — Kritis (`P0`: Stabilitas Proses, Event Loop, & Keamanan Dasar)
1. **Perbaikan Startup, Signal Handling, & Proxy Keep-Alive ([Dockerfile](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/Dockerfile#L38), [docker-compose.yml](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docker-compose.yml)):**
   - Ubah `CMD` menjadi `exec uvicorn app.main:app --host 0.0.0.0 --port ${MYSERVER_PORT} --timeout-keep-alive 75 --proxy-headers --forwarded-allow-ips="*" --timeout-graceful-shutdown 30` agar `SIGTERM` diterima langsung oleh Uvicorn dan keep-alive sinkron dengan reverse proxy/Cloudflare Tunnel.
   - Tambahkan `logging` driver (`max-size: "20m"`, `max-file: "5"`), `ulimits.nofile`, dan `stop_grace_period: 35s` di `docker-compose.yml`.
2. **Lifecycle `smbd` Anti-Orphan ([app/services/smb_manager.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py), [app/routers/system.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L207-L217)):**
   - Jalankan `smbd` secara supervised (`smbd -F --no-process-group` atau tracking child process ketat) sehingga tidak pernah menjadi orphan di host akibat `pid: host`.
   - Pastikan OTA `_delayed_restart()` memanggil `stop_backend_smbd()` sebelum keluar, dan pada `lifespan` shutdown pulihkan SMB host bila sebelumnya dimatikan oleh mode `backend` (atau beri konfigurasi eksplisit).
3. **Hilangkan Blocking I/O dari Semua `async def` & Terapkan Penulisan Atomik:**
   - Pindahkan seluruh file I/O dan SQLite calls keluar dari event loop di [`upload_direct_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L818-L869), [`upload_chunk`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L70-L119), [`update_system_backend`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L112-L245), dan [`vm_scheduler.py`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py) (`aiofiles` / `asyncio.to_thread`).
   - Terapkan penulisan staging `.tmp.<uuid>` + `os.fsync()` + `os.replace()` pada `upload_direct_file` dan `commit_file`, serta *per-`upload_id` asyncio/thread lock* di `backup.py`.
4. **Penutupan Celah Keamanan & DoS:**
   - Validasi `upload_id` (regex hex ketat), validasi batas `0 <= chunk_index < total_chunks`, gunakan [`resolve_safe_storage_target`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L157-L177) pada `commit_file` & `download_file`, serta cek kepemilikan `task_id`/`upload_id`/`file_id` di [backup.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py).
   - Tambahkan autentikasi JWT (`Depends(get_current_user)`) pada [vms.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/vms.py), [devices.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/devices.py), dan [tasks.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/tasks.py) *(wajib dikoordinasikan bersama patch Desktop agar klien mengirim Bearer token)*.
   - Tambahkan rate limiter pada endpoint login (`/auth/verify`, `/auth/login-app`, `/share/{token}/auth`, `/auth/bootstrap`) serta batas ukuran payload (`MAX_UPLOAD_SIZE`) pada OTA & upload.

### Wave 2 — Tinggi (`P1`: Jaringan, Streaming, Database, & SMB Resilience)
5. **Klien HTTP Outbound Resilien & Scheduler Paralel ([vm_scheduler.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py), [auth.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/auth.py)):**
   - Ganti `urllib.request.urlopen` (`Connection: close`) ke `httpx.AsyncClient` dengan connection pooling, *retry + exponential backoff + jitter*, dan *circuit breaker*.
   - Paralelkan polling VM di `vm_scheduler_worker_loop` dengan `asyncio.Semaphore`, ganti timer interval ke `time.monotonic()`, tangani kegagalan `wake_vm_provider()` di `execute_smart_reset()`, dan ubah urutan probing ZimaOS agar memprioritaskan `127.0.0.1:80` + cache endpoint sehat.
6. **Kepatuhan HTTP Streaming & Explorer Resumable Upload ([storage.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py), [share.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/share.py), [explorer.html](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/templates/explorer.html)):**
   - Perbaiki [`stream_file_range`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L606-L667): dukung `HEAD`, `416 Range Not Satisfiable`, clamping `end >= file_size`, suffix range `bytes=-N`, `ETag`, `Last-Modified`, dan `If-Range` / `If-None-Match`.
   - Tambahkan chunked/resumable upload di Web Explorer agar file besar stabil melewati WAN/Cloudflare Tunnel.
7. **Proteksi Operasi Berat & FUSE Guard:**
   - Kembalikan batas aman `Image.MAX_IMAGE_PIXELS` + semaphore konkurensi + LRU pruning `.thumbnails` di [`get_file_thumbnail`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L977-L1042).
   - Ubah `stream_directory_as_zip_file` menjadi streaming ZIP on-the-fly agar tidak kehabisan `/tmp` dan tidak memicu gateway timeout.
   - Jadikan `copy`, `move`, dan `delete` folder besar sebagai *background job* dengan status/progress, bungkus `os.scandir`/`entry.stat` mount FUSE dengan timeout guard, dan pindahkan sampling CPU [`_read_cpu_percent`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L248-L275) ke collector latar belakang.
8. **Tuning SQLite & Retensi Data ([database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py)):**
   - Setel `PRAGMA synchronous = NORMAL`, `PRAGMA temp_store = MEMORY`, `PRAGMA cache_size`, dan kurangi overhead per-request `sqlite3.connect` (termasuk cache user lookup singkat ber-TTL atau koneksi persistent per-thread yang bersih).
   - Tambahkan retensi/TTL cleanup otomatis untuk `activity_logs`, `upload_sessions`/`chunks` lama, dan state in-memory `vm_scheduler`.
9. **SMB Watchdog & Dynamic Mount Sync ([smb_manager.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py)):**
   - Tambahkan watchdog untuk merestart `smbd` jika crash saat `smb_mode == "backend"`.
   - Tambahkan watcher ringan direktori `/app/storage` agar disk USB/HDD baru otomatis masuk `smb.conf` via `smbcontrol reload-config`.
   - Lepaskan ketergantungan `nsenter` dari `_SMB_SYNC_LOCK` pada endpoint baca status.

### Wave 3 — Standar Industri Operasional (`P2`)
10. **Kanal Real-Time Push (WebSocket / SSE)** untuk status VM, progres job storage, perubahan `allowed_disks`, dan status SMB (mengurangi polling 3–25 detik).
11. **Token Lifecycle & Enkripsi Rahasia:** Refresh token + `token_version` untuk revokasi JWT, gunakan `stream_token` berumur 300 detik di `/player`, dan enkripsi `cloud_accounts` token serta `managed_vms.api_key` di SQLite.
12. **Observability & Konsolidasi Kode:** Pisahkan `/health/live` & `/health/ready` (cek SQLite + scheduler + `smbd`), JSON structured logging + `X-Request-ID`, endpoint `/metrics`, online backup SQLite terjadwal (`Connection.backup()`), perluas regex CORS (Tauri, CGNAT `100.64.0.0/10`, IPv6), dan pensiunkan/konsolidasikan duplikasi [dev_server.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/dev_server.py).

---

## 3. Daftar Perbaikan yang Perlu Dikerjakan di Sisi My-Server Desktop (`Beta v4.6.8+`)

Mengacu pada kode aktual `v4.6.8` (yang sudah menyelesaikan Phase 7 `WM_POWERBROADCAST`, `NotifyAddrChange`, LAN-first `resolve_smb_host`, targeted `SHCNE_DRIVEADD`/`DRIVEREMOVED`, dan `QueryDosDeviceW` cleanup), berikut perbaikan tersisa yang paling berdampak:

1. **EasyTier *Traffic-Aware Congestion Guard* & Fallback `--disable-p2p` ([easytier_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/easytier_manager.py), [myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py)):**
   - Pada monitor konektivitas (`update_metrics_loop` / `_is_server_smb_port_alive`), baca statistik byte/peer di `easytier_manager.get_peers()` sehingga jika trafik tunnel aktif atau peer terhubung, HTTP probe timeout diperlakukan sebagai kongesti (bukan tunnel putus).
   - Tambahkan deteksi kegagalan P2P berulang (NAT simetris ketat) untuk memicu fallback `--disable-p2p` (relay stabil) atau rotasi/pengurutan relay berdasarkan latensi aktual.
2. **Active-Transfer Path Freeze & *Mount Failure Cooldown* ([myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py#L7387-L7424)):**
   - Guard `_check_effective_smb_host_transition_for_server()` agar menunda `rebind_storage_pipeline("auto_route_changed")` selama ada transfer backup/file aktif.
   - Tambahkan cooldown kegagalan mount per-server (`last_smb_mount_failure_at`) agar kegagalan kredensial/port tidak memicu retry beruntun di background.
3. **`cmdkey`-First & Bounded Read-Only Liveness Probe ([smb_mount_manager.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/smb_mount_manager.py#L1373-L1378,L1776-L1803)):**
   - Pada `mount_smb_share()`, jalankan `cmdkey.exe` lalu `net.exe use <drive> <unc> /PERSISTENT:NO` tanpa password di argv CLI terlebih dahulu; hanya kirim password via argv jika percobaan pertama gagal (menjaga kebersihan keamanan proses OS).
   - Pada `open_drive_in_explorer()`, tambahkan pengecekan *bounded read-only liveness* (`os.scandir`/`os.stat` pada root drive dengan timeout `< 0.8s`) + verifikasi kecocokan host/share aktual untuk menangkap drive yang hang di level RPC/FUSE meski TCP port 445 masih terbuka.
4. **Sinkronisasi Transport & Keamanan dengan Backend Baru ([myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py#L4178,L4657-L4695,L16466-L16522)):**
   - Sertakan header `Authorization: Bearer <token>` pada panggilan `/api/v1/vms` dan `/api/v1/system/*` sebelum backend mengunci endpoint tersebut.
   - Setelah backend mengaktifkan `--timeout-keep-alive 75`, evaluasi transisi dari `"Connection": "close"` ke connection pooling (`http.client` / `requests.Session` / `httpx`) dengan *Switch-Aware* hold saat perpindahan rute agar latensi polling dan API turun drastis.
   - Ganti polling 3 detik `/api/smb/source {action: "get"}` di mode `backend` ke event listener WebSocket/SSE setelah kanal push backend tersedia.

---

## 4. Aturan Koordinasi Eksekusi (Agar Tidak Terjadi Regresi Lintas Komponen)

1. **Sinkronisasi Auth `/api/v1/vms`:** Update klien Desktop (dan Mobile) untuk mengirim Bearer token **terlebih dahulu** (atau dukung transisi dual-mode sementara di backend via feature flag/env) sebelum menegakkan `401` wajib pada `vms.py`, `devices.py`, dan `tasks.py`.
2. **Sinkronisasi Keep-Alive HTTP:** Terapkan `--timeout-keep-alive 75` di `Dockerfile` **lebih dulu** sebelum mengaktifkan connection pooling/keep-alive di `_backend_http_request` Desktop.
3. **Sinkronisasi Event Push:** Sediakan endpoint WebSocket/SSE di Backend terlebih dahulu, lalu ubah polling 3 detik `/api/smb/source` di Desktop menjadi *event-driven* dengan polling lambat (`30–60s`) hanya sebagai fallback.
