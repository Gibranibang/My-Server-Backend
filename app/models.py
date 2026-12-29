"""
Pydantic Request & Response Models for MyServer Native Backend API Contracts
"""

from typing import List, Optional, Dict, Any
from datetime import datetime

try:
    from pydantic import BaseModel, Field, ConfigDict, model_validator
except ImportError:
    class _FieldInfo:
        def __init__(self, default=..., **kwargs):
            self.default = default
            self.default_factory = kwargs.get("default_factory")
            self.alias = kwargs.get("alias")

        def get_default(self):
            if self.default is not ...:
                if isinstance(self.default, list):
                    return list(self.default)
                if isinstance(self.default, dict):
                    return dict(self.default)
                return self.default
            if callable(self.default_factory):
                return self.default_factory()
            return None

    def _dump_value(v: Any) -> Any:
        if isinstance(v, BaseModel):
            return v.model_dump()
        if isinstance(v, list):
            return [_dump_value(i) for i in v]
        if isinstance(v, dict):
            return {k: _dump_value(val) for k, val in v.items()}
        return v

    class BaseModel:
        __alias_map__ = {}
        __field_infos__ = {}

        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__(**kwargs)
            alias_map: Dict[str, str] = {}
            field_infos: Dict[str, _FieldInfo] = {}
            for base in reversed(cls.__mro__[1:]):
                alias_map.update(getattr(base, "__alias_map__", {}))
                field_infos.update(getattr(base, "__field_infos__", {}))
            for attr_name, attr_val in list(cls.__dict__.items()):
                if isinstance(attr_val, _FieldInfo):
                    field_infos[attr_name] = attr_val
                    if attr_val.alias:
                        alias_map[attr_val.alias] = attr_name
                    setattr(cls, attr_name, attr_val.get_default())
            cls.__alias_map__ = alias_map
            cls.__field_infos__ = field_infos

        def __init__(self, **kwargs):
            cls = self.__class__
            data = dict(kwargs)
            for alias_key, field_name in getattr(cls, "__alias_map__", {}).items():
                if alias_key in data and field_name not in data:
                    data[field_name] = data[alias_key]

            annotations: Dict[str, Any] = {}
            for base in reversed(cls.__mro__):
                if base is BaseModel or base is object:
                    continue
                annotations.update(getattr(base, "__annotations__", {}))
            field_infos = getattr(cls, "__field_infos__", {})
            for name in annotations:
                if name.startswith("__") or name == "model_config":
                    continue
                if name not in data:
                    if name in field_infos:
                        data[name] = field_infos[name].get_default()
                    elif hasattr(cls, name):
                        val = getattr(cls, name)
                        if isinstance(val, list):
                            data[name] = list(val)
                        elif isinstance(val, dict):
                            data[name] = dict(val)
                        else:
                            data[name] = val
            for k, v in data.items():
                setattr(self, k, v)

        def model_dump(self) -> Dict[str, Any]:
            return {k: _dump_value(v) for k, v in self.__dict__.items()}

        def dict(self) -> Dict[str, Any]:
            return self.model_dump()

    def Field(default=..., **kwargs):
        return _FieldInfo(default=default, **kwargs)

    def ConfigDict(**kwargs):
        return dict(kwargs)

    def model_validator(**kwargs):
        return lambda fn: fn


# ==============================================================================
# SYSTEM & HEALTH MODELS
# ==============================================================================

class HealthResponse(BaseModel):
    status: str = Field(..., example="ok")
    app: str = Field(..., example="MyServer Native Backend")
    version: str = Field(..., example="1.0.0")
    timestamp: str
    boot_id: str = Field("", description="ID proses unik untuk verifikasi restart nyata pasca-OTA")


class StorageStats(BaseModel):
    total_bytes: int
    used_bytes: int
    free_bytes: int
    percent_used: float


class SystemInfoResponse(BaseModel):
    version: str
    hostname: str
    server_name: str = ""
    storage: StorageStats
    total_devices: int
    total_tasks: int
    total_backed_up_files: int
    total_backed_up_bytes: int


class SystemUpdateResponse(BaseModel):
    status: str = Field(..., example="success")
    message: str
    old_version: str
    new_version: str
    backup_dir: Optional[str] = None
    files_extracted: int = 0
    files_removed: int = 0
    rebuild_required: bool = False
    backups_pruned: int = 0
    boot_id: Optional[str] = None


class PowerControlRequest(BaseModel):
    action: str = Field(..., example="restart", description="Aksi daya: restart atau shutdown")


class PowerControlResponse(BaseModel):
    status: str = Field(..., example="success")
    action: str
    message: str


# ==============================================================================
# AUTHENTICATION MODELS
# ==============================================================================

class AuthVerifyRequest(BaseModel):
    username: str
    password: Optional[str] = None
    zimaos_token: Optional[str] = None


class AuthResponse(BaseModel):
    success: bool
    access_token: str
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    user_id: int
    username: str
    display_name: Optional[str] = None
    expires_in_hours: int
    role: Optional[str] = "user"
    allowed_disks: Optional[List[str]] = []
    has_avatar: bool = False
    avatar_url: Optional[str] = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., description="Refresh token sesi MyServer")


class UserCreateRequest(BaseModel):
    username: str = Field(..., description="Nama pengguna baru")
    password: str = Field(..., description="Kata sandi akun")
    role: Optional[str] = Field("user", description="Peran: admin atau user")
    allowed_disks: Optional[List[str]] = Field(default=[], description="Daftar nama disk/folder yang diizinkan untuk di-mount")


class UserUpdateRequest(BaseModel):
    password: Optional[str] = Field(None, description="Kata sandi baru (kosongkan jika tidak diubah)")
    role: Optional[str] = Field(None, description="Peran baru: admin atau user")
    allowed_disks: Optional[List[str]] = Field(None, description="Daftar nama disk baru yang diizinkan")


class UserItemResponse(BaseModel):
    id: int
    username: str
    role: str
    allowed_disks: List[str]
    created_at: Optional[str] = None


class UserListResponse(BaseModel):
    users: List[UserItemResponse]
    total: int


# ==============================================================================
# DEVICE MODELS
# ==============================================================================

class DeviceRegisterRequest(BaseModel):
    device_id: str = Field(..., description="ID unik permanen perangkat (UUID/Hardware hash)")
    device_name: str = Field(..., description="Nama perangkat yang mudah dibaca")
    device_type: str = Field(..., description="windows, android, ios, linux, macos")
    app_version: str = Field(..., description="Versi MyServer Desktop atau Mobile")
    username: Optional[str] = Field(None, description="Nama pengguna pemilik perangkat (opsional; default akun pemanggil)")
    ip_address: Optional[str] = Field("", description="Alamat IP perangkat")
    mac_address: Optional[str] = Field("", description="Alamat MAC perangkat")
    device_fingerprint: Optional[str] = Field("", description="Sidik perangkat deterministik lintas browser")
    browser_name: Optional[str] = Field("", description="Nama browser klien jika sesi web")
    known_ips: Optional[List[str]] = Field(default=None, description="Daftar alamat IP lokal/mesh perangkat")
    channel: Optional[str] = Field(default=None, description="Channel aktif: desktop_agent, web_session, smb")
    smb_drive: Optional[str] = Field(default="", description="Huruf drive SMB yang sedang terpasang")
    route: Optional[str] = Field(default="", description="Rute koneksi aktif (LAN, EasyTier, ZeroTier, Remote)")


class DeviceResponse(BaseModel):
    device_id: str
    device_name: str
    device_type: str
    app_version: str
    username: Optional[str] = ""
    display_name: Optional[str] = ""
    ip_address: Optional[str] = ""
    mac_address: Optional[str] = ""
    device_fingerprint: Optional[str] = ""
    known_ips: List[str] = Field(default_factory=list)
    channels: Dict[str, Any] = Field(default_factory=dict)
    last_seen: Optional[str] = None
    created_at: Optional[str] = None


class DeviceHeartbeatRequest(BaseModel):
    device_id: str
    ip_address: Optional[str] = ""
    mac_address: Optional[str] = ""
    device_fingerprint: Optional[str] = ""
    browser_name: Optional[str] = ""
    known_ips: Optional[List[str]] = None
    channel: Optional[str] = None
    smb_drive: Optional[str] = ""
    route: Optional[str] = ""


# ==============================================================================
# BACKUP TASK MODELS
# ==============================================================================

class TaskCreateRequest(BaseModel):
    task_id: str = Field(..., description="ID unik tugas backup")
    device_id: str
    task_name: str
    target_folder: str = Field(..., description="Subdirektori tujuan di server")
    sync_mode: str = Field("one_way", description="one_way (client->server) atau mirror")
    username: Optional[str] = Field(None, description="Pemilik akun tugas backup untuk isolasi data (default akun pemanggil)")


class TaskResponse(BaseModel):
    task_id: str
    device_id: str
    task_name: str
    target_folder: str
    sync_mode: str
    username: Optional[str] = ""
    status: str
    total_files: int
    total_bytes: int
    last_run: Optional[str] = None
    created_at: Optional[str] = None


# ==============================================================================
# BACKUP DEDUPLICATION & CHUNKED UPLOAD MODELS
# ==============================================================================

class FileHashItem(BaseModel):
    relative_path: str = Field(..., description="Jalur berkas relatif terhadap root folder backup")
    file_hash: str = Field(..., description="SHA-256 berkas utuh")
    file_size: int = Field(..., description="Ukuran berkas dalam bytes")
    modified_time: int = Field(..., description="Timestamp modifikasi lokal (epoch seconds)")


class CheckHashesRequest(BaseModel):
    task_id: str
    files: List[FileHashItem]


class CheckHashesResponse(BaseModel):
    needed_files: List[FileHashItem] = Field(..., description="Daftar berkas yang belum ada atau berubah di server")
    existing_files: List[str] = Field(..., description="Daftar relative_path yang sudah identik di server (hemat upload)")
    total_checked: int
    skipped_count: int


class InitUploadRequest(BaseModel):
    task_id: str
    relative_path: str
    file_size: int
    file_hash: str
    total_chunks: int
    force_reset: bool = False


class InitUploadResponse(BaseModel):
    upload_id: str
    total_chunks: int
    uploaded_chunks: List[int]
    missing_chunks: List[int]


class UploadChunkResponse(BaseModel):
    status: str = "chunk_received"
    upload_id: str
    chunk_index: int
    bytes_received: int


class CommitFileRequest(BaseModel):
    upload_id: str
    modified_time: int


class CommitFileResponse(BaseModel):
    status: str = "file_committed"
    file_id: int
    task_id: str
    relative_path: str
    file_size: int
    file_hash: str
    storage_path: str
    version: int


class FileItemResponse(BaseModel):
    file_id: int
    task_id: str
    relative_path: str
    file_size: int
    file_hash: str
    modified_time: int
    storage_path: str
    status: str
    version: int
    created_at: str
    updated_at: str


class FileListResponse(BaseModel):
    task_id: str
    total_files: int
    total_bytes: int
    files: List[FileItemResponse]


# ==============================================================================
# STORAGE BROWSE & STREAMING MODELS (TIER 1)
# ==============================================================================

class StorageFileEntry(BaseModel):
    name: str
    relative_path: str
    is_dir: bool
    size: int
    mtime: float
    extension: str
    mime_type: str
    can_delete: Optional[bool] = None


class StorageBrowseFilesResponse(BaseModel):
    current_path: str
    parent_path: str
    items: List[StorageFileEntry]
    total_count: int
    folders_count: int
    files_count: int
    effective_role: Optional[str] = None
    is_share_root: Optional[bool] = None


# ==============================================================================
# STORAGE DISK & MOUNT MODELS (ROLE-BASED ACL)
# ==============================================================================

class StorageDiskItem(BaseModel):
    name: str = Field(..., description="Nama disk, partisi, atau direktori mount storage")
    relative_path: str = Field(..., description="Jalur relatif terhadap root storage")
    label: Optional[str] = Field(None, description="Label disk atau sistem berkas jika ada")
    mount_point: Optional[str] = Field(None, description="Titik mount sistem berkas")
    total_bytes: int = Field(0, description="Total kapasitas penyimpanan dalam bytes")
    used_bytes: int = Field(0, description="Kapasitas penyimpanan yang telah terpakai dalam bytes")
    free_bytes: int = Field(0, description="Kapasitas penyimpanan yang masih tersedia dalam bytes")
    is_accessible: bool = Field(True, description="Status izin akses akun pengguna terhadap disk ini")
    is_remote: bool = Field(False, description="True jika mount berasal dari FUSE/cloud/jaringan remote")


DiskEntry = StorageDiskItem


class StorageDisksResponse(BaseModel):
    disks: List[StorageDiskItem] = Field(..., description="Daftar partisi dan mount disk storage")
    total_disks: int = Field(..., description="Total jumlah disk yang ditemukan")
    username: Optional[str] = Field("admin", description="Nama pengguna pemanggil")
    is_admin: bool = Field(True, description="Status hak akses administrator")


# ==============================================================================
# CLOUD STORAGE & GOOGLE DRIVE MULTI-ACCOUNT MODELS
# ==============================================================================

class CloudAccountItemResponse(BaseModel):
    id: int
    user_id: int
    provider: str
    email: str
    display_name: Optional[str] = None
    quota_total: int = 0
    quota_used: int = 0
    status: str = "connected"
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CloudAccountListResponse(BaseModel):
    accounts: List[CloudAccountItemResponse]
    total_count: int
    username: str


class CloudAccountConnectRequest(BaseModel):
    provider: str = Field("gdrive", description="Provider cloud (gdrive, onedrive, dropbox)")
    email: str = Field(..., description="Alamat email akun Google / Cloud")
    display_name: Optional[str] = Field(None, description="Nama tampilan akun")
    access_token: Optional[str] = Field(None, description="OAuth Access Token")
    refresh_token: Optional[str] = Field(None, description="OAuth Refresh Token")
    token_expiry: Optional[str] = Field(None, description="Waktu kedaluwarsa token")
    quota_total: Optional[int] = Field(16106127360, description="Total kuota cloud (default 15GB)")
    quota_used: Optional[int] = Field(0, description="Kuota terpakai dalam bytes")


# ==============================================================================
# VIRTUAL MACHINE MODELS (v1.4.1 - Server Managed VMs & 24/7 Automation)
# ==============================================================================

DAY_NUM_TO_STR = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}


def normalize_days_list(raw_days: Any) -> List[str]:
    """Konversi daftar hari aktif dari array angka [0..6] atau string ke format ['Sun', 'Mon', ...]."""
    if not isinstance(raw_days, list):
        return ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    res = []
    for d in raw_days:
        if isinstance(d, int) and d in DAY_NUM_TO_STR:
            res.append(DAY_NUM_TO_STR[d])
        elif str(d).strip().isdigit() and int(str(d).strip()) in DAY_NUM_TO_STR:
            res.append(DAY_NUM_TO_STR[int(str(d).strip())])
        elif str(d).strip():
            res.append(str(d).strip())
    return res if res else ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class VmCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: str = Field(..., description="Unique VM identifier (e.g. vm_instabox_xxx)")
    name: str = Field(..., description="Nama Virtual Machine")
    provider: str = Field("instabox", description="Provider: instabox atau manual")
    status: str = Field("sleeping", description="Status awal: running, sleeping, stopped")
    ssh_host: Optional[str] = Field("", alias="sshHost", description="Host atau IP gateway SSH")
    ssh_port: int = Field(22, alias="sshPort", description="Port SSH")
    ssh_user: Optional[str] = Field("", alias="sshUser", description="Username SSH")
    token_expiry: Optional[str] = Field("", alias="tokenExpiry", description="Masa berlaku token")
    web_port: Optional[int] = Field(None, alias="webPort", description="Port layanan web opsional")
    web_url: Optional[str] = Field(None, alias="webUrl", description="URL layanan web")
    screen_url: Optional[str] = Field(None, alias="screenUrl", description="URL konsol web / layar virtual")
    screen_target: Optional[str] = Field("ask", alias="screenOpenTarget", description="Target pembukaan layar virtual: ask, window, browser")
    api_key: Optional[str] = Field(None, alias="apiKey", description="API Key InstaBox (ibk_...)")
    machine_id: Optional[str] = Field(None, alias="machineId", description="Machine ID InstaBox untuk auto-connect")
    keep_alive_enabled: bool = Field(False, alias="keepAliveEnabled", description="Mode Always-On 24/7 anti-sleep")
    auto_on_enabled: bool = Field(False, alias="autoOnEnabled", description="Aktifkan jadwal nyala otomatis")
    auto_on_mode: str = Field("clock", description="Mode nyala otomatis: clock atau after_off")
    auto_on_time: str = Field("07:00", description="Jam nyala format HH:MM")
    auto_on_delay_min: int = Field(60, description="Jeda nyala setelah mati")
    auto_on_delay_unit: str = Field("minutes", description="Satuan jeda: seconds, minutes, hours")
    auto_on_days: List[str] = Field(default=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], description="Hari aktif")
    auto_restart_enabled: bool = Field(False, alias="autoRestartEnabled", description="Aktifkan jadwal restart otomatis")
    auto_restart_mode: str = Field("interval", description="Mode restart: interval atau clock")
    auto_restart_val: int = Field(7, description="Nilai interval restart")
    auto_restart_unit: str = Field("hours", description="Satuan interval: hours, minutes, seconds")
    auto_restart_time: str = Field("03:00", description="Waktu restart jam tertentu format HH:MM")
    smart_reset_cycle: str = Field("sleep_2s", description="Siklus reset runtime 8 jam: sleep_2s atau full_reboot")
    runtime_limit_hours: int = Field(8, description="Batas runtime continuous VM InstaBox (-1 = unlimited)")
    max_runtime_minutes: Optional[int] = Field(None, description="Batas runtime presisi dalam menit (-1 = unlimited)")
    runtime_minutes: int = Field(0, alias="runtimeMinutes", description="Waktu runtime berjalan (menit)")
    schedule_timezone: Optional[str] = Field("", alias="scheduleTimezone", description="Timezone IANA untuk jadwal jam VM")
    tz_offset_minutes: Optional[int] = Field(None, alias="tzOffsetMinutes", description="Offset UTC dalam menit (fallback jika IANA tidak tersedia)")
    telemetry: Optional[Dict[str, Any]] = Field(default=None, description="Data metrik CPU, RAM, Disk, Jaringan")
    force_recreate: Optional[bool] = Field(False, alias="forceRecreate", description="Izinkan pembuatan ulang eksplisit saat migrasi kembali ke server meski tombstone aktif")

    @model_validator(mode="before")
    @classmethod
    def unpack_nested_schedules(cls, data: Any) -> Any:
        return _unpack_vm_schedule_fields(data)


def _unpack_vm_schedule_fields(data: Any) -> Any:
    """Menormalisasi payload snake_case/camelCase dan struktur jadwal nested untuk create/update VM."""
    if not isinstance(data, dict):
        return data

    if "keepAliveEnabled" in data and data["keepAliveEnabled"] is not None:
        data["keep_alive_enabled"] = bool(data["keepAliveEnabled"])
    elif "keep_alive_enabled" in data and data["keep_alive_enabled"] is not None:
        data["keepAliveEnabled"] = bool(data["keep_alive_enabled"])

    if "maxRuntimeMinutes" in data and data["maxRuntimeMinutes"] is not None and data.get("max_runtime_minutes") is None:
        data["max_runtime_minutes"] = int(data["maxRuntimeMinutes"])
    elif "max_runtime_minutes" in data and data["max_runtime_minutes"] is not None and data.get("maxRuntimeMinutes") is None:
        data["maxRuntimeMinutes"] = int(data["max_runtime_minutes"])

    if "timezone" in data and not data.get("schedule_timezone") and not data.get("scheduleTimezone"):
        data["schedule_timezone"] = str(data["timezone"] or "").strip()

    ar = data.get("autoRestart")
    if isinstance(ar, dict):
        if "enabled" in ar and ar["enabled"] is not None:
            data["auto_restart_enabled"] = bool(ar.get("enabled"))
            data["autoRestartEnabled"] = bool(ar.get("enabled"))
        if "mode" in ar:
            data["auto_restart_mode"] = str(ar.get("mode"))
        if "intervalValue" in ar:
            data["auto_restart_val"] = int(ar.get("intervalValue") or 7)
        if "intervalUnit" in ar:
            data["auto_restart_unit"] = str(ar.get("intervalUnit") or "hours")
        if "clockTime" in ar:
            data["auto_restart_time"] = str(ar.get("clockTime") or "03:00")
        if "resetCycleMode" in ar:
            data["smart_reset_cycle"] = str(ar.get("resetCycleMode") or "sleep_2s")
    elif "autoRestartEnabled" in data and data["autoRestartEnabled"] is not None:
        data["auto_restart_enabled"] = bool(data["autoRestartEnabled"])

    ao = data.get("autoOn")
    if isinstance(ao, dict):
        if "enabled" in ao and ao["enabled"] is not None:
            data["auto_on_enabled"] = bool(ao.get("enabled"))
            data["autoOnEnabled"] = bool(ao.get("enabled"))
        if "mode" in ao:
            data["auto_on_mode"] = str(ao.get("mode"))
        if "clockTime" in ao:
            data["auto_on_time"] = str(ao.get("clockTime") or "07:00")
        if "delayValue" in ao:
            data["auto_on_delay_min"] = int(ao.get("delayValue") or 60)
        if "delayUnit" in ao:
            data["auto_on_delay_unit"] = str(ao.get("delayUnit") or "minutes")
        if "days" in ao:
            data["auto_on_days"] = normalize_days_list(ao.get("days"))
    elif "autoOnEnabled" in data and data["autoOnEnabled"] is not None:
        data["auto_on_enabled"] = bool(data["autoOnEnabled"])

    if "auto_on_days" in data:
        data["auto_on_days"] = normalize_days_list(data.get("auto_on_days"))

    return data


class VmUpdateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    name: Optional[str] = None
    status: Optional[str] = None
    ssh_host: Optional[str] = Field(None, alias="sshHost")
    ssh_port: Optional[int] = Field(None, alias="sshPort")
    ssh_user: Optional[str] = Field(None, alias="sshUser")
    token_expiry: Optional[str] = Field(None, alias="tokenExpiry")
    web_port: Optional[int] = Field(None, alias="webPort")
    web_url: Optional[str] = Field(None, alias="webUrl")
    screen_url: Optional[str] = Field(None, alias="screenUrl")
    screen_target: Optional[str] = Field(None, alias="screenOpenTarget")
    api_key: Optional[str] = Field(None, alias="apiKey")
    machine_id: Optional[str] = Field(None, alias="machineId")
    keep_alive_enabled: Optional[bool] = Field(None, alias="keepAliveEnabled")
    auto_on_enabled: Optional[bool] = Field(None, alias="autoOnEnabled")
    auto_on_mode: Optional[str] = None
    auto_on_time: Optional[str] = None
    auto_on_delay_min: Optional[int] = None
    auto_on_delay_unit: Optional[str] = None
    auto_on_days: Optional[List[str]] = None
    auto_restart_enabled: Optional[bool] = Field(None, alias="autoRestartEnabled")
    auto_restart_mode: Optional[str] = None
    auto_restart_val: Optional[int] = None
    auto_restart_unit: Optional[str] = None
    auto_restart_time: Optional[str] = None
    smart_reset_cycle: Optional[str] = None
    runtime_limit_hours: Optional[int] = None
    max_runtime_minutes: Optional[int] = None
    runtime_minutes: Optional[int] = Field(None, alias="runtimeMinutes")
    schedule_timezone: Optional[str] = Field(None, alias="scheduleTimezone")
    tz_offset_minutes: Optional[int] = Field(None, alias="tzOffsetMinutes")
    telemetry: Optional[Dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def unpack_nested_schedules_update(cls, data: Any) -> Any:
        return _unpack_vm_schedule_fields(data)


class VmItemResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: str
    name: str
    provider: str
    status: str
    ssh_host: str = Field(..., alias="sshHost")
    ssh_port: int = Field(22, alias="sshPort")
    ssh_user: str = Field("", alias="sshUser")
    token_expiry: Optional[str] = Field("", alias="tokenExpiry")
    web_port: Optional[int] = Field(None, alias="webPort")
    web_url: Optional[str] = Field(None, alias="webUrl")
    screen_url: Optional[str] = Field(None, alias="screenUrl")
    screen_target: Optional[str] = Field("ask", alias="screenOpenTarget")
    api_key: Optional[str] = Field(None, alias="apiKey")
    machine_id: Optional[str] = Field(None, alias="machineId")
    keep_alive_enabled: bool = Field(False, alias="keepAliveEnabled")
    auto_on_enabled: bool = Field(False, alias="autoOnEnabled")
    auto_on_mode: str = "clock"
    auto_on_time: str = "07:00"
    auto_on_delay_min: int = 60
    auto_on_delay_unit: str = "minutes"
    auto_on_days: List[str] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    auto_restart_enabled: bool = Field(False, alias="autoRestartEnabled")
    auto_restart_mode: str = "interval"
    auto_restart_val: int = 7
    auto_restart_unit: str = "hours"
    auto_restart_time: str = "03:00"
    smart_reset_cycle: str = "sleep_2s"
    runtime_limit_hours: int = 8
    max_runtime_minutes: Optional[int] = None
    runtime_minutes: int = Field(0, alias="runtimeMinutes")
    schedule_timezone: Optional[str] = Field("", alias="scheduleTimezone")
    tz_offset_minutes: Optional[int] = Field(None, alias="tzOffsetMinutes")
    telemetry: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    autoRestart: Optional[Dict[str, Any]] = None
    autoOn: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def populate_schedules_and_camel(self):
        extra = getattr(self, "__pydantic_extra__", None)
        if extra is not None:
            extra.pop("_db_snapshot", None)
            if "maxRuntimeMinutes" not in extra:
                if self.max_runtime_minutes is not None:
                    extra["maxRuntimeMinutes"] = self.max_runtime_minutes
                else:
                    extra["maxRuntimeMinutes"] = -1 if self.runtime_limit_hours < 0 else self.runtime_limit_hours * 60
        if not self.autoRestart:
            self.autoRestart = {
                "enabled": self.auto_restart_enabled,
                "mode": self.auto_restart_mode,
                "intervalValue": self.auto_restart_val,
                "intervalUnit": self.auto_restart_unit,
                "clockTime": self.auto_restart_time,
                "resetCycleMode": self.smart_reset_cycle,
            }
        if not self.autoOn:
            self.autoOn = {
                "enabled": self.auto_on_enabled,
                "mode": self.auto_on_mode,
                "clockTime": self.auto_on_time,
                "delayValue": self.auto_on_delay_min,
                "delayUnit": self.auto_on_delay_unit or "minutes",
                "days": self.auto_on_days,
            }
        return self


class VmListResponse(BaseModel):
    vms: List[VmItemResponse]
    server_time: str


class VmActionResponse(BaseModel):
    status: str = Field(..., example="ok")
    message: str
    vm_id: str
    action: str
    details: Optional[Dict[str, Any]] = None


# ==============================================================================
# SMB ENGINE & FIRST-RUN BOOTSTRAP MODELS (v1.4.1)
# ==============================================================================

class SmbShareItem(BaseModel):
    name: str
    path: str
    valid_users: List[str] = Field(default_factory=list)
    writable: bool = True


class SmbStatusResponse(BaseModel):
    mode: str = "zimaos"
    backend_smbd_running: bool = False
    zimaos_smbd_running: bool = True
    port_445_owner: str = "zimaos"
    simulation_mode: bool = False
    conf_path: str = ""
    shares_count: int = 0
    shares: List[SmbShareItem] = Field(default_factory=list)
    users_count: int = 0
    message: Optional[str] = None


class SmbModeRequest(BaseModel):
    mode: str
    username: Optional[str] = None
    password: Optional[str] = None


class SmbSharesResponse(BaseModel):
    mode: str = "zimaos"
    shares: List[SmbShareItem] = Field(default_factory=list)
    username: str = ""
    is_admin: bool = False


class BootstrapStatusResponse(BaseModel):
    needs_bootstrap: bool
    total_users: int = 0


class BootstrapAdminRequest(BaseModel):
    username: str
    password: str


class StreamTokenRequest(BaseModel):
    path: str


class StreamTokenResponse(BaseModel):
    success: bool = True
    stream_token: str
    token_type: str = "stream"
    path: str
    expires_in: int = 300


# ==============================================================================
# PUBLIC SHARE LINK MODELS (SHL-01)
# ==============================================================================

class PublicShareCreateRequest(BaseModel):
    path: str
    label: Optional[str] = None
    expires_in_hours: Optional[float] = None
    expires_at: Optional[str] = None
    password: Optional[str] = None
    public_base_url: Optional[str] = None
    role: Optional[str] = Field("viewer", description="Peran tautan publik: viewer atau editor")
    max_upload_mb: Optional[int] = Field(None, description="Batas ukuran per berkas dalam MB (None = tanpa batas)")


class PublicShareSettingsRequest(BaseModel):
    public_base_url: Optional[str] = ""


class PublicShareAuthRequest(BaseModel):
    password: str = ""


class ShareMkdirRequest(BaseModel):
    subpath: Optional[str] = ""
    name: str = ""


class ShareDeleteRequest(BaseModel):
    subpath: str = ""


# ==============================================================================
# INTERNAL ACCOUNT SHARING & RENAME MODELS (SHRL-02)
# ==============================================================================

class InternalShareCreateRequest(BaseModel):
    target_path: str
    grantee_username: str
    role: str = Field("viewer", description="Peran berbagi internal: viewer, editor, atau administrator")


class InternalShareUpdateRequest(BaseModel):
    role: str = Field(..., description="Peran baru berbagi internal: viewer, editor, atau administrator")


class RenameRequest(BaseModel):
    path: str
    new_name: str
    username: Optional[str] = None


class SelfProfileUpdateRequest(BaseModel):
    username: Optional[str] = None
    display_name: Optional[str] = None
    current_password: Optional[str] = None
    new_password: Optional[str] = None


class WorkspacePrefsRequest(BaseModel):
    recent_files: Optional[List[Dict[str, Any]]] = None
    favorite_folders: Optional[List[Dict[str, Any]]] = None
    dashboard_layout: Optional[Dict[str, Any]] = None


class GalleryConfigRequest(BaseModel):
    folders: List[str] = Field(default_factory=list)


class GalleryFavoriteRequest(BaseModel):
    path: str = Field(...)
    favorite: Optional[bool] = Field(default=None)


class BatchDownloadRequest(BaseModel):
    paths: List[str] = Field(..., min_length=1)


class ArchiveExtractRequest(BaseModel):
    path: str = Field(...)
    mode: str = Field(default="folder")
    password: Optional[str] = Field(default=None)


class ArchiveCompressRequest(BaseModel):
    paths: List[str] = Field(..., min_length=1)
    archive_name: Optional[str] = Field(default=None)


# ==============================================================================
# MUSIC LIBRARY ACCOUNT SYNC MODELS
# ==============================================================================

class MusicFavoriteToggleRequest(BaseModel):
    track_key: str = Field(...)
    favorite: Optional[bool] = Field(default=None)


class MusicPlaylistUpsertRequest(BaseModel):
    id: Optional[str] = Field(default=None)
    name: Optional[str] = Field(default=None)
    tracks: Optional[List[str]] = Field(default=None)


class MusicPlayEventRequest(BaseModel):
    track_key: str = Field(...)
    played_at: Optional[int] = Field(default=None)


class MusicUserStateUpdateRequest(BaseModel):
    last_played: Optional[Dict[str, Any]] = Field(default=None)
    server_folders: Optional[List[str]] = Field(default=None)
    audio_prefs: Optional[Dict[str, Any]] = Field(default=None)


class MusicLibraryMergeRequest(BaseModel):
    favorites: Optional[List[str]] = Field(default=None)
    playlists: Optional[List[Dict[str, Any]]] = Field(default=None)
    play_counts: Optional[Dict[str, int]] = Field(default=None)
    recently_played: Optional[Dict[str, int]] = Field(default=None)
    last_played: Optional[Dict[str, Any]] = Field(default=None)
    server_folders: Optional[List[str]] = Field(default=None)
    audio_prefs: Optional[Dict[str, Any]] = Field(default=None)



