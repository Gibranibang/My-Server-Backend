# Audit Stabilitas, Konektivitas, & Jaringan MyServer Native Backend (`v1.4.8`)

**Tanggal Audit:** 2026-11-22  
**Target Kodebase:** `MyServer Backend by algitha` (`v1.4.8` / [app/](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app), [Dockerfile](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/Dockerfile), [docker-compose.yml](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docker-compose.yml), [install_zimaos.sh](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/install_zimaos.sh))  
**Integrasi Terkait:** Klien Desktop [myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py)  
**Benchmark Standar Industri:** Self-hosted NAS/Cloud & Backup Daemon sejenis (*Nextcloud, Seafile, Syncthing, FileBrowser, TrueNAS, Kopia*)

---

## Ringkasan Eksekutif

Pada versi **v1.4.8**, `MyServer Backend` telah memiliki fondasi fungsional yang kuat: SQLite mode `WAL`, timeout guard non-blocking pada `shutil.disk_usage()` untuk mount FUSE/cloud, penghapusan *crawl* `os.walk(storage_root)` berkala, tuning Samba 4 ramah FUSE dengan direktori lock/cache TDB di `/dev/shm` (`tmpfs`), Activity Lease InstaBox untuk fitur *Always-On*, serta OTA update dengan staging & rollback.

Namun, hasil audit kode sumber menemukan sejumlah **kelemahan kritis (P0)** dan **tinggi (P1)** pada lapisan *event loop*, manajemen proses container, resiliensi jaringan, konkurensi database, keamanan otorisasi, serta *observability* yang perlu diperbaiki agar backend benar-benar memenuhi standar reliabilitas produksi 24/7.

---

## 1. Stabilitas Aplikasi (*Application & Runtime Stability*)

### 1.1 Blocking File & SQLite I/O di Dalam `async def` Event Loop (`P0 — Kritis`)
Pada Uvicorn *single-worker*, memanggil operasi disk atau SQLite sinkron di dalam coroutine `async def` akan membekukan **seluruh event loop** (termasuk endpoint `/health`, `vm_scheduler`, dan request klien lain):
- **Direct Storage Upload:** [`upload_direct_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L818-L869) bertipe `async def`, tetapi memanggil `os.makedirs()`, `open(target_file, "wb")`, `f_out.write(chunk)`, dan SQLite `log_activity()` secara sinkron. Saat menulis berkas besar ke HDD atau mount FUSE (`rclone`/Google Drive), event loop berhenti total dan berisiko membuat Docker `HEALTHCHECK` gagal.
- **Chunked Backup Upload:** [`upload_chunk`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L70-L119) bertipe `async def`, namun melakukan `os.makedirs()`, `open(chunk_file_path, "wb")`, `f_out.write()`, `os.remove()`, dan SQLite `save_chunk_record()` secara sinkron di *event loop*.
- **OTA Update:** [`update_system_backend`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L112-L245) bertipe `async def`, memuat seluruh payload `.zip` ke RAM via `await file.read()` tanpa batas ukuran, lalu menjalankan `open().write()`, `zipfile.is_zipfile()`, dan `apply_ota_zip()` secara sinkron di *event loop*.
- **VM Scheduler:** [`wake_vm_provider`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L515-L571), [`sleep_vm_provider`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L574-L635), dan [`execute_smart_reset`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L638-L666) adalah `async def`, tetapi memanggil `update_vm_runtime_and_status()` dan `log_activity()` sinkron tanpa `asyncio.to_thread()`.

**Rekomendasi Standar Industri:**  
Gunakan `aiofiles` / `aiosqlite` atau pindahkan seluruh I/O disk dan SQLite ke fungsi `def` / `anyio.to_thread.run_sync()` dengan *bounded threadpool*.

---

### 1.2 Penulisan File Non-Atomik & Race Condition Retry (`P0 — Integritas Data`)
- **Overwrite Langsung di Storage Upload:** [`upload_direct_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L850-L856) menulis langsung ke `target_file`. Jika koneksi terputus di tengah atau server crash, berkas tujuan tertinggal dalam kondisi korup/setengah tertulis dan menimpa berkas lama yang valid.
- **Merge Backup Non-Atomik:** [`commit_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L158-L178) menggabungkan potongan chunk langsung ke `final_full_path` sebelum memverifikasi SHA-256 total. Bila hash gagal, `os.remove(final_full_path)` dijalankan — menghancurkan salinan file sebelumnya jika sebelumnya ada.
- **Tanpa Lock Per-`upload_id`:** Retry paralel dari klien saat jaringan fluktuatif dapat membuat dua request `upload-chunk` menulis `chunk_XXXXXX.part` yang sama secara bersamaan, atau dua request `commit-file` saling bertabrakan saat salah satu memanggil `shutil.rmtree(session_temp_dir)`.

**Rekomendasi Standar Industri:**  
Selalu tulis ke berkas staging `.tmp.<uuid>` di direktori/filesystem yang sama -> `flush()` + `os.fsync()` -> verifikasi SHA-256 -> `os.replace()` (atomik di POSIX), disertai *per-session lock* (`upload_id`).

---

### 1.3 Lifecycle Container, Sinyal `SIGTERM`, & Risiko Orphan `smbd` (`P0 — Kritis`)
- **Shell `sh -c` Tanpa `exec`:** Di [Dockerfile](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/Dockerfile#L38):
  ```dockerfile
  CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${MYSERVER_PORT}"]
  ```
  Tanpa `exec`, `/bin/sh` memegang sinyal dan tidak meneruskan `SIGTERM` ke `uvicorn`. Ketika `docker stop` atau `docker compose down` dijalankan, container macet menunggu grace timeout (10 detik) lalu dibunuh paksa via `SIGKILL`. Akibatnya [`lifespan`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/main.py#L40-L58) shutdown (`stop_vm_scheduler()`, `stop_backend_smbd()`) **tidak dieksekusi**.
- **Kombinasi Berbahaya `pid: host` + `smbd -D`:** [docker-compose.yml](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docker-compose.yml#L11) mengaktifkan `pid: host`, sedangkan [`set_smb_mode`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L1262-L1263) men-fork `smbd -D` (daemonize). Proses `smbd` reparent ke `PID 1` host. Jika container kena `SIGKILL` atau restart OTA via `os._exit(1)` ([system.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L216), yang juga belum memanggil `stop_backend_smbd()`), proses `smbd` yatim tetap hidup di host dan mengunci port 445.
- **Konfigurasi Compose Tanpa Guard Produksi:** [docker-compose.yml](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/docker-compose.yml) berjalan dengan `privileged: true` + `network_mode: host` + `pid: host` tanpa batas `logging` (`max-size`/`max-file`), tanpa `ulimits` (`nofile`), dan tanpa `stop_grace_period`.

**Rekomendasi Standar Industri:**  
Ganti menjadi `exec uvicorn ...`, jalankan `smbd -F --no-process-group` (foreground di bawah supervisor internal container agar mati bersih bersama container), pastikan OTA shutdown memanggil cleanup SMB, dan tambahkan rotasi log Docker + batas FD (`nofile`).

---

### 1.4 Risiko OOM, Hang Operasi Berat Sinkron, & Bottleneck Threadpool (`P1 — Tinggi`)
- **Decompression Bomb & Cache Tak Terbatas:** [`get_file_thumbnail`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L1019) menyetel `Image.MAX_IMAGE_PIXELS = None` tanpa batas ukuran file input dan tanpa semaphore konkurensi. Gambar beresolusi ekstrem dapat memicu OOM-kill container. Direktori `.thumbnails` ([storage.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L1005)) juga tidak pernah di-prune.
- **Pembuatan ZIP Sinkron Sebelum Streaming:** [`stream_directory_as_zip_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/share.py#L453-L512) mengompres seluruh folder ke `SpooledTemporaryFile` (RAM 16 MB lalu `/tmp` container) sebelum byte pertama dikirim. Folder berukuran multi-GB dapat memenuhi `/tmp` container rootfs dan memicu timeout HTTP (`504`/`524`) di reverse proxy/browser.
- **`copy` / `move` / `delete` Folder Sinkron:** [`copy_files_or_folders`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L1115-L1181), [`move_files_or_folders`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L1185-L1252), dan [`delete_file_or_folder`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L1256-L1306) mengeksekusi `shutil.copytree` / `shutil.rmtree` sinkron dalam HTTP handler. Untuk folder besar atau mount FUSE, request menggantung hingga timeout proxy tanpa progress tracking.
- **Syscall `os.scandir` / `entry.stat` Tanpa Timeout Guard:** Timeout guard baru membungkus `shutil.disk_usage()` di [`_get_cached_disk_usage`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L88-L142), sedangkan `os.scandir()` & `entry.stat()` di [`browse_files_and_folders`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L557-L574) dan [`get_storage_disks`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L307-L330) masih berjalan langsung dan bisa memblokir worker thread bila mount FUSE/rclone macet.
- **Sampling CPU Blocking:** [`_read_cpu_percent`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L248-L275) selalu melakukan `time.sleep(0.08)` pada setiap poll `/api/v1/system/vitals` karena `psutil` tidak terpasang di [requirements.txt](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/requirements.txt).
- **Task Fire-and-Forget Tidak Terkelola:** [`create_or_register_vm`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/vms.py#L64) dan [`update_vm`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/vms.py#L82) memanggil `asyncio.create_task()` tanpa referensi task set dan tanpa `add_done_callback()` untuk menangkap exception.

---

### 1.5 Database SQLite & Manajemen State (`P1 — Tinggi`)
- **Open/Close Koneksi Per Pemanggilan & Missing WAL Pragmas:** [`get_db`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L235-L249) membuka `sqlite3.connect()` baru setiap kali dipanggil — termasuk oleh [`verify_active_jwt_user`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/auth.py#L225) di *setiap* request terautentikasi. `PRAGMA synchronous = NORMAL`, `PRAGMA temp_store = MEMORY`, dan `PRAGMA cache_size` belum disetel per koneksi. Pada upload paralel 4 chunk (`save_chunk_record` di [database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L771-L789)), setiap chunk memicu `INSERT` + `UPDATE` dengan subquery `SELECT COUNT(*)`, berisiko memicu `database is locked` saat bersaing dengan `vm_scheduler` dan `log_activity`.
- **Pertumbuhan Data Tanpa Retensi:**
  - `activity_logs` ([database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L113-L121)) terus bertambah tanpa batas; filter `LIKE '%username%'` di [`get_activity_logs`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L896) memicu *full table scan*.
  - [`cleanup_temp_storage`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L948-L953) hanya menandai sesi kedaluwarsa menjadi `'failed'`, tidak pernah membersihkan baris lama tabel `upload_sessions` dan `chunks`.
- **State In-Memory Mengunci Single-Worker:** `_active_sessions`, `_deleted_vms_tombstone` ([database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L847,L982)), dan state `vm_scheduler` ([vm_scheduler.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L114-L118)) seluruhnya disimpan di RAM proses sehingga hilang saat restart dan mencegah backend diskalakan ke multi-worker.
- **Duplikasi Implementasi `dev_server.py`:** [dev_server.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/dev_server.py) (2.720 baris) menduplikasi hampir seluruh endpoint FastAPI dengan `ThreadingHTTPServer` stdlib, menciptakan risiko *implementation drift* tinggi.

---

## 2. Stabilitas Konektivitas (*Connectivity & Protocol Stability*)

### 2.1 Tuning Uvicorn Keep-Alive & Reverse Proxy Headers (`P0 — Akar Socket Reset`)
- [Dockerfile](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/Dockerfile#L38) menjalankan `uvicorn` tanpa `--timeout-keep-alive` (default **5 detik**), tanpa `--proxy-headers`, tanpa `--forwarded-allow-ips`, dan tanpa `--limit-concurrency`.
- Di belakang Nginx, Traefik, atau Cloudflare Tunnel (keep-alive upstream standar 60–90 detik), timeout 5 detik memicu *keep-alive close race* (`502 Bad Gateway` / `ConnectionResetError` / `WinError 10054`). Gejala ini terbukti di sisi klien [`_backend_http_request`](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py#L4657-L4666) yang terpaksa memakai `"Connection": "close"` di setiap request.
- Tanpa `--proxy-headers`, IP klien pada [`stream_media`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L704) selalu tercatat sebagai IP proxy lokal (`127.0.0.1`).

**Rekomendasi Standar Industri:**  
Setel `--timeout-keep-alive 75 --proxy-headers --forwarded-allow-ips="*" --timeout-graceful-shutdown 30 --limit-concurrency ...`.

---

### 2.2 Kepatuhan HTTP Range, `HEAD`, & Caching (`P1 — Media Streaming & Resume`)
Pada [`stream_file_range`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L606-L667) (dipakai juga oleh [`stream_public_share_content`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/share.py#L1145)):
1. **Tidak Mengembalikan `416 Range Not Satisfiable`:** Saat `start >= file_size` atau range tidak valid, fungsi jatuh ke `200 OK` mengirim seluruh file dari awal.
2. **Range `end >= file_size` Tidak Di-clamp:** Jika klien meminta `bytes=100-999999999`, syarat `end < file_size` (baris 630) gagal lalu mengirim `200 OK` file penuh, bukan `206` sampai `file_size - 1` sesuai RFC 9110.
3. **Suffix Range (`bytes=-500`) Salah:** Baris 628–629 mengubah `bytes=-500` menjadi byte `0..500` (awal file), bukan 500 byte terakhir.
4. **Tidak Mendukung `HEAD`:** Route `@router.get` FastAPI menolak `HEAD` dengan `405 Method Not Allowed`, padahal media player (VLC, ExoPlayer, AVPlayer) dan download manager mengirim `HEAD` untuk mengecek `Accept-Ranges` dan `Content-Length`.
5. **Tidak Ada `ETag`, `Last-Modified`, `If-Range`, `If-None-Match`:** Klien resume download tidak dapat memvalidasi apakah file di server berubah di tengah jeda transfer.

---

### 2.3 Ketiadaan Kanal Real-Time Push (WebSocket / SSE) (`P1 — Efisiensi Konektivitas`)
- Klien desktop & web saat ini mengandalkan *short-polling* REST berulang (`/api/v1/vms`, `/health`, `/api/v1/storage/disks`, `/api/v1/smb/status`) setiap 3–25 detik.
- Pada jaringan WAN/P2P atau mobile, polling konstan memicu overhead handshake dan penundaan pembaruan state.
- **Standar Industri:** Sediakan kanal **WebSocket** atau **SSE (Server-Sent Events)** dengan *ping/pong heartbeat* untuk mendorong event perubahan VM, progres background job, perubahan `allowed_disks`, dan status SMB secara real-time.

---

### 2.4 Stabilitas Konektivitas Engine SMB (`smb_manager.py`) (`P1 — Tinggi`)
- **Tanpa Watchdog Auto-Recovery `smbd`:** Jika daemon `smbd` mati saat `smb_mode == "backend"`, tidak ada pengawas latar belakang yang merestartnya otomatis.
- **Teardown Tidak Mengembalikan SMB Host:** [`lifespan`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/main.py#L54-L57) memanggil `stop_backend_smbd()`, namun tidak menghidupkan kembali `smb.service` ZimaOS saat backend dihentikan — membuat port 445 kosong jika container di-stop.
- **Lock Contention `_SMB_SYNC_LOCK`:** [`get_smb_status`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L1182-L1222) memegang `_SMB_SYNC_LOCK` saat memanggil `nsenter` ke host (timeout 3–8 detik), sehingga pembacaan status bisa memblokir operasi auth/user sync.
- **Tidak Ada Mount Watcher untuk Disk Baru:** Drive USB/HDD baru yang di-mount ke `/app/storage/*` setelah startup tidak otomatis masuk `smb.conf` sebelum `/api/v1/smb/sync` dipanggil manual atau ada mutasi user.
- **Akun UNIX Ephemeral di Container:** `useradd` menulis ke `/etc/passwd` lapisan container yang hilang tiap recreate image, sehingga [`initialize_smb_on_startup`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L1353-L1372) harus mengeksekusi ulang semua `useradd`/`smbpasswd` secara sinkron saat startup.

---

### 2.5 Cakupan Regex CORS (`P2 — Menengah`)
- [`CORSMiddleware`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/main.py#L76-L86) hanya mengizinkan `http(s)://(localhost|127.0.0.1|192.168.x.x|10.x.x.x|172.x.x.x|*.local|*.lan)`.
- Origin Tauri Desktop (`tauri://localhost`, `http://tauri.localhost`, `https://tauri.localhost`), subnet overlay CGNAT (`100.64.0.0/10`), serta IPv6 (`[::1]`) tidak cocok oleh regex default tanpa override env `MYSERVER_CORS_ORIGINS`.

---

## 3. Stabilitas Jaringan (*Network Resilience & Throughput*)

### 3.1 HTTP Client Outbound Tanpa Pooling, Retry, atau Circuit Breaker (`P0/P1`)
- [`_make_http_request`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L40-L78), [`verify_with_zimaos`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/auth.py#L197-L231), dan [`control_system_power`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L457-L466) memakai `urllib.request.urlopen` dengan `"Connection": "close"`.
- Akibatnya: setiap request ke `api.instabox.sh` mengulang TCP + TLS handshake, tidak memiliki *exponential backoff + jitter* saat glitch jaringan/5xx/429, dan tidak punya *circuit breaker*.
- Pada [`execute_smart_reset`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L649-L665), jika `sleep_vm_provider()` sukses lalu `wake_vm_provider()` gagal karena gangguan jaringan sesaat, status reset tetap ditandai selesai dan VM tertinggal mati.
- [`ZIMAOS_LOGIN_CANDIDATES`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/auth.py#L144-L154) mencoba `172.17.0.1:80` sebelum `127.0.0.1:80`; di container `network_mode: host`, jika firewall memblokir bridge `docker0`, setiap login ZimaOS terhambat 5 detik timeout lebih dulu.

### 3.2 Scheduler VM Sekuensial & Clock Drift (`P1 — Tinggi`)
- [`vm_scheduler_worker_loop`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/vm_scheduler.py#L669-L763) melakukan polling semua VM secara berurutan. Jika ada beberapa VM dan API InstaBox melambat (10 detik timeout × 3–4 request per VM), total durasi loop melampaui 60 detik sehingga jadwal berbasis menit (`current_hhmm == target_time`) bisa terlewat.
- Cooldown internal memakai `time.time()` (wall-clock), bukan `time.monotonic()`, sehingga rentan terhadap lompatan jam NTP.

### 3.3 Web Explorer Upload Belum Resumable (`P1 — Tinggi`)
- Di [explorer.html](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/templates/explorer.html#L3502-L3557), upload lewat browser memakai single-shot `POST /api/v1/storage/upload` tanpa chunking, tanpa resume, tanpa retry, dan tanpa `xhr.timeout`. Di koneksi WAN/seluler atau di balik tunnel dengan batas payload per-request (seperti Cloudflare), upload file besar gagal total.

### 3.4 Tidak Ada Rate Limiting & Batas Payload (`P0/P1`)
- Tidak ada *rate limiting* pada `/api/v1/auth/verify`, `/api/v1/auth/login-app`, `/api/v1/share/{token}/auth`, dan `/api/v1/auth/bootstrap`. Karena PBKDF2 menjalankan 100.000 iterasi per request, serangan brute-force paralel sekaligus dapat menimbulkan *CPU exhaustion DoS*.
- Tidak ada batas ukuran maksimal payload pada `/api/v1/system/update` (dibaca penuh ke RAM) maupun `/api/v1/storage/upload`.

---

## 4. Celah Keamanan & Observability (Menunjang Standar Industri)

1. **Endpoint Tanpa Autentikasi & Otorisasi Kepemilikan (`P0 — Kritis`):**
   - Seluruh endpoint pada [vms.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/vms.py#L36-L160), [devices.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/devices.py#L14-L87), dan [tasks.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/tasks.py#L14-L79) belum diproteksi `Depends(get_current_user)` — bahkan `GET /api/v1/vms` mengekspos `api_key` InstaBox dan detail SSH dalam bentuk plaintext. *(Catatan integrasi: klien desktop di [myserver_core_service.py](file:///data/home/workspace/Antigravity/My-Server%20Desktop/Beta/myserver_core_service.py#L4178) saat ini memanggil `/api/v1/vms` tanpa header `Authorization`, sehingga penegakan JWT wajib diselaraskan bersama pembaruan klien Desktop/Mobile).*
   - Pada [backup.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L30-L243): tidak ada cek kepemilikan `task_id`/`upload_id`/`file_id` milik user pemanggil; [`upload_chunk`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L83) menggabung `TEMP_DIR` + `upload_id` tanpa validasi path traversal; [`commit_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L152-L154) dan [`download_file`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/backup.py#L238) tidak memakai [`resolve_safe_storage_target`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/services/smb_manager.py#L157-L177).
2. **Siklus Token & Enkripsi Rahasia DB (`P1`):**
   - JWT berlaku 30 hari ([config.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/config.py#L70)) tanpa refresh token dan tanpa revokasi (`token_version` / blacklist saat ganti password atau logout).
   - `cloud_accounts.access_token` / `refresh_token` ([database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L130-L131)) dan `managed_vms.api_key` ([database.py](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/database.py#L156)) tersimpan plaintext di SQLite.
   - [`get_media_player`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/storage.py#L756) meneruskan token JWT via query string `?token=...` alih-alih menukarnya dengan `stream_token` berumur 300 detik.
3. **Observability, Readiness Probe, & Backup DB (`P1/P2`):**
   - [`get_health`](file:///data/home/workspace/Antigravity/MyServer%20Backend%20by%20algitha/app/routers/system.py#L30-L40) baru mengembalikan `"ok"` statis tanpa memverifikasi konektivitas SQLite, heartbeat `vm_scheduler`, atau status `smbd`.
   - Belum ada JSON structured logging, `X-Request-ID` tracing, metrik `/metrics` (Prometheus), maupun backup otomatis SQLite (`sqlite3.Connection.backup()`).

---

## 5. Ringkasan Roadmap Prioritas

| Prioritas | Fokus | Perbaikan Utama |
|---|---|---|
| **P0** | Runtime & Process Safety | Pakai `exec uvicorn ... --timeout-keep-alive 75 --proxy-headers`, jalankan `smbd -F` terkelola, pastikan OTA memanggil shutdown SMB bersih |
| **P0** | Async Event Loop & Integritas | Pindahkan semua disk/SQLite I/O keluar dari `async def`, gunakan *atomic staging + `os.replace()`*, lock per-`upload_id` |
| **P0** | Security & DoS Protection | Tutup traversal & cek kepemilikan di `backup.py`, amankan `vms.py`/`devices.py`/`tasks.py` selaras dengan klien, tambah rate limiter & batas upload |
| **P1** | Network & Streaming | Migrasi HTTP outbound ke `httpx.AsyncClient` (pooling + retry + circuit breaker), paralelkan `vm_scheduler`, perbaiki HTTP Range (`416`, suffix, `HEAD`, `ETag`), tambah chunked upload untuk Explorer |
| **P1** | SQLite & Resource Control | Setel `PRAGMA synchronous=NORMAL` & caching/pooling, retensi `activity_logs`/`upload_sessions`/`.thumbnails`, proteksi `Image.MAX_IMAGE_PIXELS`, streaming ZIP on-the-fly, async job untuk copy/move/delete |
| **P2** | Real-time & Operasional | Kanal WebSocket/SSE untuk event live, enkripsi secret cloud/VM di DB, refresh token + revokasi, `/health/ready` + JSON log + `/metrics`, pensiunkan duplikasi `dev_server.py` |
