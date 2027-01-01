import type {
  CastStatus,
  Song,
  BackupCheck,
  BackupStatus,
  UpdateStatus,
  CodecInput,
  CodecZeroSettings,
  CodecZeroState,
  OutputsPatch,
  OutputsState,
  HdmiPatch,
  HdmiState,
  RestreamSettings,
  RestreamState,
  UsbAudioPatch,
  UsbAudioState,
  InkyState,
  LcdPlateState,
  LcdSetting,
  LedMatrixState,
  MatrixLayout,
  AddDrivePayload,
  BrowseResult,
  BtDevice,
  BtLinkSignal,
  BtAdapterState,
  BtStatus,
  FmTxMeters,
  FmTxSettings,
  FmTxState,
  DeviceConfig,
  DiscoverStation,
  FileSource,
  LogoBatchStatus,
  ProbeCandidate,
  ProbeResult,
  AlarmInput,
  LoudnessState,
  LoudnessTarget,
  SleepAction,
  TimersState,
  ScheduleInput,
  SchedulesState,
  StationSyncState,
  StreamCheckStatus,
  SystemResources,
  NetworkStatus,
  EthernetConfig,
  EthernetStatus,
  PlayerStatus,
  GpioSummary,
  RadioSetupStatus,
  RadioStatus,
  SourceInfo,
  Stream,
  WebLink,
  RecordingSettings,
  RecordingStatus,
  RecordingsResponse,
  StreamSettings,
  StreamSettingsResponse,
  WebLinkPlaylist,
  FilePlaylist,
  FileSearchResponse,
  WebLinksResponse,
  StreamInput,
  UsbTrack,
  WebAuthStatus,
  HttpsStatus,
  HealthResponse,
  HealthSettings,
  MqttSettings,
  MqttUpdate,
} from "../types";

function errorMessage(body: string, fallback: string): string {
  if (!body) return fallback;
  try {
    const parsed = JSON.parse(body) as { detail?: string | { msg: string }[] };
    if (typeof parsed.detail === "string") return parsed.detail;
    if (Array.isArray(parsed.detail)) {
      return parsed.detail.map((d) => d.msg).join(", ");
    }
  } catch {
    /* not JSON */
  }
  return body;
}

function apiToken(): string | null {
  try {
    return sessionStorage.getItem("safydo_token");
  } catch {
    return null; // storage blocked: every call would otherwise throw here
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers, ...rest } = init ?? {};
  const token = apiToken();
  // A ceiling, not a target: the slowest real calls (finding a stream behind
  // a website, a Bluetooth scan) take well under a minute. A request the
  // board never answers must end, not hold the button busy forever.
  const ctl = rest.signal ? null : new AbortController();
  const timer = ctl ? window.setTimeout(() => ctl.abort(), 90_000) : undefined;
  let res: Response;
  try {
    res = await fetch(path, {
      ...rest,
      signal: rest.signal ?? ctl?.signal,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { "X-Safydo-Token": token } : {}),
        ...headers,
      },
    });
  } catch (e) {
    if (ctl?.signal.aborted) throw new Error("The player did not answer in time");
    throw e;
  } finally {
    window.clearTimeout(timer);
  }
  if (!res.ok) {
    throw new Error(errorMessage(await res.text(), res.statusText));
  }
  return res.json() as Promise<T>;
}

/** Where a station's stored logo is served from. */
export const logoUrl = (name: string) => `/api/logos/${encodeURIComponent(name)}`;

export const api = {
  health: () => request<{ status: string; phase: number }>("/api/health"),
  status: () => request<PlayerStatus>("/api/status?deep=0"),
  streams: (favorites = false, all = false) =>
    request<Stream[]>(`/api/streams?favorites=${favorites}&all=${all}`),
  playStream: (id: string) =>
    request<PlayerStatus["player"]>(
      `/api/play/stream/${encodeURIComponent(id)}`,
      { method: "POST" }
    ),
  addStream: (input: StreamInput) =>
    request<Stream>("/api/streams", { method: "POST", body: JSON.stringify(input) }),
  /** known: the ids this page loaded; stations it never saw are then kept. */
  replaceStreams: (streams: Stream[], known?: string[]) =>
    request<Stream[]>("/api/streams", { method: "PUT", body: JSON.stringify({ streams, known }) }),
  timers: () => request<TimersState>("/api/timers"),
  loudness: () => request<LoudnessState>("/api/loudness"),
  setLoudness: (body: { enabled?: boolean; target?: LoudnessTarget }) =>
    request<LoudnessState>("/api/loudness", { method: "PUT", body: JSON.stringify(body) }),
  /** No id: every station. */
  measureLoudness: (id?: string) =>
    request<LoudnessState>("/api/loudness/measure", { method: "POST", body: JSON.stringify({ id }) }),
  /** No action: the running timer keeps its own. */
  setSleep: (minutes: number, action?: SleepAction) =>
    request<TimersState>("/api/timers/sleep", { method: "PUT", body: JSON.stringify({ minutes, action }) }),
  setTimezone: (timezone: string) =>
    request<TimersState>("/api/clock", { method: "PUT", body: JSON.stringify({ timezone }) }),
  saveAlarm: (alarm: AlarmInput, id?: string) =>
    request<TimersState>(id ? `/api/alarms/${encodeURIComponent(id)}` : "/api/alarms", {
      method: id ? "PUT" : "POST",
      body: JSON.stringify(alarm),
    }),
  deleteAlarm: (id: string) => request<TimersState>(`/api/alarms/${encodeURIComponent(id)}`, { method: "DELETE" }),
  tryAlarm: (id: string) => request<TimersState>(`/api/alarms/${encodeURIComponent(id)}/try`, { method: "POST" }),
  snoozeAlarm: () => request<TimersState>("/api/alarms/snooze", { method: "POST" }),
  dismissAlarm: () => request<TimersState>("/api/alarms/dismiss", { method: "POST" }),
  schedules: () => request<SchedulesState>("/api/schedules"),
  saveSchedule: (item: ScheduleInput, id?: string) =>
    request<SchedulesState>(id ? `/api/schedules/${encodeURIComponent(id)}` : "/api/schedules", {
      method: id ? "PUT" : "POST",
      body: JSON.stringify(item),
    }),
  deleteSchedule: (id: string) => request<SchedulesState>(`/api/schedules/${encodeURIComponent(id)}`, { method: "DELETE" }),
  stopSchedule: (id: string) => request<SchedulesState>(`/api/schedules/${encodeURIComponent(id)}/stop`, { method: "POST" }),
  stationSync: () => request<StationSyncState>("/api/stations/sync"),
  setStationSync: (body: { enabled?: boolean; host?: string; favorites?: boolean }) =>
    request<StationSyncState>("/api/stations/sync", { method: "PUT", body: JSON.stringify(body) }),
  resolveStationSync: (remove: boolean, token: string) =>
    request<StationSyncState>("/api/stations/sync/resolve", { method: "POST", body: JSON.stringify({ remove, token }) }),
  probeStream: (input: string) =>
    request<ProbeResult>("/api/streams/probe", { method: "POST", body: JSON.stringify({ input }) }),
  setFavorite: (id: string, favorite: boolean) =>
    request<Stream>(`/api/streams/${encodeURIComponent(id)}/favorite`, {
      method: "POST",
      body: JSON.stringify({ favorite }),
    }),
  uploadEinkLogo: (id: string, image: Blob) =>
    request<{ stream: Stream }>(`/api/streams/${encodeURIComponent(id)}/logo/upload?epaper=true`, {
      method: "POST",
      headers: { "Content-Type": image.type || "application/octet-stream" },
      body: image,
    }),
  setEink: (id: string, patch: { eink?: string; eink_logo?: string }) =>
    request<Stream>(`/api/streams/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  /** Pictures on the station's website to pick a logo from, the likely ones first. */
  logoOptions: (id: string, opts: { url?: string; name?: string; homepage?: string }) =>
    request<{ website: string | null; images: { url: string; label: string }[] }>(
      `/api/streams/${encodeURIComponent(id)}/logo/options`,
      { method: "POST", body: JSON.stringify(opts) }
    ),
  findLogo: (
    id: string,
    opts: { url?: string; name?: string; homepage?: string; hint?: string; only_hint?: boolean } = {}
  ) =>
    request<{ stream: Stream; found: boolean; source?: string }>(
      `/api/streams/${encodeURIComponent(id)}/logo`,
      { method: "POST", body: JSON.stringify(opts) }
    ),
  /** [image]: a file (uploaded or pasted) or SVG markup pasted as text. */
  uploadLogo: (id: string, image: Blob | string) => {
    const body = typeof image === "string" ? new Blob([image], { type: "image/svg+xml" }) : image;
    return request<{ stream: Stream; found: boolean; source?: string }>(
      `/api/streams/${encodeURIComponent(id)}/logo/upload`,
      { method: "POST", body, headers: { "Content-Type": body.type || "application/octet-stream" } }
    );
  },
  update: () => request<UpdateStatus>("/api/update"),
  checkUpdate: () => request<UpdateStatus>("/api/update/check?force=true", { method: "POST" }),
  startUpdate: (sha: string) =>
    request<UpdateStatus>("/api/update/start", { method: "POST", body: JSON.stringify({ sha }) }),
  backup: () => request<BackupStatus>("/api/backup"),
  checkBackup: (file: File) =>
    request<BackupCheck>("/api/backup/check", {
      method: "POST",
      body: file,
      headers: { "Content-Type": "application/zip" },
      signal: AbortSignal.timeout(600_000), // megabytes over a slow WiFi dongle
    }),
  restoreBackup: (token: string, groups: string[]) =>
    request<{ ok: boolean }>("/api/backup/restore", { method: "POST", body: JSON.stringify({ token, groups }) }),
  undoBackup: () => request<{ ok: boolean }>("/api/backup/undo", { method: "POST" }),
  btSignal: () => request<{ signal: BtLinkSignal | null }>("/api/bt/signal"),
  mqtt: () => request<MqttSettings>("/api/mqtt"),
  setMqtt: (body: MqttUpdate) =>
    request<MqttSettings>("/api/mqtt", { method: "PUT", body: JSON.stringify(body) }),
  mqttReconnect: () => request<MqttSettings>("/api/mqtt/reconnect", { method: "POST" }),
  /** kind: ca | cert | key. pem null removes the file. */
  setMqttTls: (kind: "ca" | "cert" | "key", pem: string | null) =>
    request<MqttSettings>(`/api/mqtt/tls/${kind}`, {
      method: pem == null ? "DELETE" : "PUT",
      ...(pem == null ? {} : { body: pem, headers: { "Content-Type": "application/x-pem-file" } }),
    }),
  webAuth: () => request<WebAuthStatus>("/api/auth"),
  setWebAuth: (body: { enabled: boolean; username?: string; password?: string }) =>
    request<WebAuthStatus>("/api/auth", { method: "PUT", body: JSON.stringify(body) }),
  https: () => request<HttpsStatus>("/api/https"),
  setHttps: (enabled: boolean) =>
    request<HttpsStatus>("/api/https", { method: "PUT", body: JSON.stringify({ enabled }) }),
  clearLogo: (id: string) =>
    request<Stream>(`/api/streams/${encodeURIComponent(id)}/logo`, { method: "DELETE" }),
  streamCheck: () => request<StreamCheckStatus>("/api/streams/check"),
  startStreamCheck: () => request<StreamCheckStatus>("/api/streams/check", { method: "POST" }),
  streamAlternatives: (id: string) =>
    request<ProbeCandidate[]>(`/api/streams/${encodeURIComponent(id)}/alternatives`),
  patchStream: (
    id: string,
    fields: Partial<Pick<Stream, "name" | "url" | "homepage" | "disabled" | "favorite">>
  ) =>
    request<Stream>(`/api/streams/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(fields) }),
  systemResources: () => request<SystemResources>("/api/system/resources"),
  logoBatch: () => request<LogoBatchStatus>("/api/streams/logos/batch"),
  startLogoBatch: (only_missing: boolean) =>
    request<LogoBatchStatus>("/api/streams/logos/batch", {
      method: "POST",
      body: JSON.stringify({ only_missing }),
    }),
  deleteStream: (id: string) =>
    request<{ ok: boolean; removed: string }>(`/api/streams/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  getConfig: () => request<DeviceConfig>("/api/config"),
  radio: () => request<RadioStatus>("/api/radio"),
  radioPlay: (frequency_khz?: number) =>
    request<RadioStatus>("/api/radio/play", { method: "POST", body: JSON.stringify({ frequency_khz }) }),
  radioTune: (frequency_khz: number) =>
    request<RadioStatus>("/api/radio/tune", { method: "POST", body: JSON.stringify({ frequency_khz }) }),
  radioSeek: (up: boolean) =>
    request<RadioStatus>("/api/radio/seek", { method: "POST", body: JSON.stringify({ up }) }),
  radioMono: (enabled: boolean) =>
    request<RadioStatus>("/api/radio/mono", { method: "POST", body: JSON.stringify({ enabled }) }),
  radioStop: () => request<RadioStatus>("/api/radio/stop", { method: "POST" }),
  radioScan: () => request<RadioStatus>("/api/radio/scan", { method: "POST" }),
  radioAddPreset: (name: string, frequency_khz: number) =>
    request<RadioStatus>("/api/radio/presets", { method: "POST", body: JSON.stringify({ name, frequency_khz }) }),
  radioDeletePreset: (frequency_khz: number) =>
    request<RadioStatus>(`/api/radio/presets/${frequency_khz}`, { method: "DELETE" }),
  reboot: () => request<{ status: string }>("/api/system/reboot", { method: "POST" }),
  radioSetup: () => request<RadioSetupStatus>("/api/radio/setup"),
  radioSetupFetch: () => request<RadioSetupStatus>("/api/radio/setup/fetch", { method: "POST" }),
  radioSetupInstall: () =>
    request<RadioSetupStatus>("/api/radio/setup/install", {
      method: "POST",
      body: JSON.stringify({ accept_licence: true }),
    }),
  radioSetupCancel: () => request<RadioSetupStatus>("/api/radio/setup/cancel", { method: "POST" }),
  hardwareScan: () => request<GpioSummary>("/api/hardware/scan", { method: "POST" }),
  putConfig: (
    patch: Partial<
      Pick<
        DeviceConfig,
        | "resume_on_boot"
        | "rewind_minutes"
        | "autoconnect_strategy"
        | "wedge_reboot"
        | "leds_enabled"
        | "leds_brightness"
        | "leds_fitted"
        | "radio_enabled"
        | "radio_resume_on_boot"
        | "radio_rds_region"
      >
    > & {
      source_enabled?: Record<string, boolean>;
      jamendo_client_id?: string;
      recording?: Partial<RecordingSettings>;
      modules?: Partial<NonNullable<DeviceConfig["modules"]>>;
      panel_order?: NonNullable<DeviceConfig["panel_order"]>;
    }
  ) => request<DeviceConfig>("/api/config", { method: "PUT", body: JSON.stringify(patch) }),
  sources: () => request<SourceInfo[]>("/api/sources"),
  sourceGenres: (id: string) => request<string[]>(`/api/sources/${encodeURIComponent(id)}/genres`),
  sourceBrowse: (id: string, opts: { genre?: string; q?: string; page?: number } = {}) => {
    const p = new URLSearchParams();
    if (opts.genre) p.set("genre", opts.genre);
    if (opts.q) p.set("q", opts.q);
    if (opts.page) p.set("page", String(opts.page));
    return request<DiscoverStation[]>(`/api/sources/${encodeURIComponent(id)}/browse?${p}`);
  },
  playUrl: (url: string, name?: string, genre?: string, live?: boolean) =>
    request<PlayerStatus["player"]>("/api/play/url", {
      method: "POST",
      body: JSON.stringify({ url, name, genre, ...(live === undefined ? {} : { live }) }),
    }),
  playFile: (path: string) =>
    request<PlayerStatus["player"]>("/api/play/file", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  cast: () => request<CastStatus>("/api/cast"),
  songs: () => request<{ recent: Song[]; liked: Song[] }>("/api/songs"),
  likeSong: (title: string, station: string, liked: boolean) =>
    request<{ ok: boolean }>("/api/songs/like", { method: "POST", body: JSON.stringify({ title, station, liked }) }),
  clearSongs: () => request<{ ok: boolean }>("/api/songs", { method: "DELETE" }),
  links: () => request<WebLinksResponse>("/api/links"),
  addLink: (url: string) =>
    request<WebLink>("/api/links", { method: "POST", body: JSON.stringify({ url }) }),
  deleteLink: (id: string) =>
    request<{ ok: boolean }>(`/api/links/${encodeURIComponent(id)}`, { method: "DELETE" }),
  playLink: (id: string) =>
    request<PlayerStatus["player"]>(`/api/play/link/${encodeURIComponent(id)}`, { method: "POST" }),
  setLinkCookies: (platform: string, content: string) =>
    request<WebLinksResponse["cookies"]>(`/api/links/cookies/${encodeURIComponent(platform)}`, {
      method: "PUT",
      body: JSON.stringify({ content }),
    }),
  deleteLinkCookies: (platform: string) =>
    request<WebLinksResponse["cookies"]>(`/api/links/cookies/${encodeURIComponent(platform)}`, {
      method: "DELETE",
    }),
  createLinkPlaylist: (name: string) =>
    request<WebLinkPlaylist>("/api/links/playlists", { method: "POST", body: JSON.stringify({ name }) }),
  updateLinkPlaylist: (
    id: string,
    patch: Partial<Pick<WebLinkPlaylist, "name" | "link_ids" | "shuffle" | "loop">>
  ) =>
    request<WebLinkPlaylist>(`/api/links/playlists/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteLinkPlaylist: (id: string) =>
    request<{ ok: boolean }>(`/api/links/playlists/${encodeURIComponent(id)}`, { method: "DELETE" }),
  /** No start: from the top, or anywhere when the playlist is shuffled. */
  playLinkPlaylist: (id: string, start?: number) =>
    request<PlayerStatus["player"]>(`/api/play/link-playlist/${encodeURIComponent(id)}${start === undefined ? "" : `?start=${start}`}`, {
      method: "POST",
    }),
  next: () => request("/api/transport/next", { method: "POST" }),
  prev: () => request("/api/transport/prev", { method: "POST" }),
  streamSettings: () => request<StreamSettingsResponse>("/api/stream-settings"),
  putStreamSettings: (patch: Partial<StreamSettings> & { reset?: boolean }) =>
    request<StreamSettingsResponse>("/api/stream-settings", { method: "PUT", body: JSON.stringify(patch) }),
  setHostname: (name: string, force = false) =>
    request<{ hostname: string; mdns: string; url: string }>("/api/system/hostname", {
      method: "POST",
      body: JSON.stringify({ name, force }),
    }),
  systemHealth: (usage = false) => request<HealthResponse>(`/api/system/health${usage ? "?usage=true" : ""}`),
  setSystemHealth: (body: Partial<HealthSettings>) =>
    request<HealthResponse>("/api/system/health", { method: "PUT", body: JSON.stringify(body) }),
  recordings: () => request<RecordingsResponse>("/api/recordings"),
  startRecording: () => request<RecordingStatus>("/api/recordings/start", { method: "POST" }),
  stopRecording: () => request<RecordingStatus>("/api/recordings/stop", { method: "POST" }),
  renameRecording: (id: string, name: string) =>
    request<{ id: string; name: string }>(`/api/recordings/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ name }),
    }),
  deleteRecording: (id: string) =>
    request<{ ok: boolean }>(`/api/recordings/${encodeURIComponent(id)}`, { method: "DELETE" }),
  playRecording: (id: string) =>
    request<PlayerStatus["player"]>(`/api/play/recording/${encodeURIComponent(id)}`, { method: "POST" }),
  recordingDownloadUrl: (id: string) => `/api/recordings/${encodeURIComponent(id)}/download`,
  goLive: () => request("/api/transport/live", { method: "POST" }),
  seek: (position: number) =>
    request("/api/transport/seek", { method: "POST", body: JSON.stringify({ position }) }),
  pause: () => request("/api/transport/pause", { method: "POST" }),
  resume: () => request("/api/transport/resume", { method: "POST" }),
  toggle: () => request("/api/transport/toggle", { method: "POST" }),
  stop: () => request("/api/transport/stop", { method: "POST" }),
  volume: (level: number) =>
    request("/api/volume", {
      method: "PUT",
      body: JSON.stringify({ level }),
    }),
  mute: (muted: boolean) =>
    request<PlayerStatus["player"]>("/api/mute", {
      method: "PUT",
      body: JSON.stringify({ muted }),
    }),
  volumeFollow: (enabled: boolean) =>
    request<PlayerStatus["player"]>("/api/volume/follow", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    }),
  usbList: () => request<UsbTrack[]>("/api/usb"),
  usbScan: () => request<UsbTrack[]>("/api/usb/scan", { method: "POST" }),
  filesSources: () => request<FileSource[]>("/api/files/sources"),
  filesSearch: (source: string, path: string, q: string) =>
    request<FileSearchResponse>(
      `/api/files/search?source=${encodeURIComponent(source)}&path=${encodeURIComponent(path)}&q=${encodeURIComponent(q)}`
    ),
  playFolder: (body: {
    source: string;
    path: string;
    recursive: boolean;
    shuffle: boolean;
    loop: boolean;
    start_path?: string;
  }) => request<PlayerStatus["player"]>("/api/play/folder", { method: "POST", body: JSON.stringify(body) }),
  folderModes: (modes: { shuffle?: boolean; loop?: boolean }) =>
    request<{ ok: boolean }>("/api/play/folder/modes", { method: "PUT", body: JSON.stringify(modes) }),
  filePlaylists: () => request<{ playlists: FilePlaylist[] }>("/api/files/playlists"),
  createFilePlaylist: (name: string, paths: string[] = []) =>
    request<{ id: string; name: string }>("/api/files/playlists", {
      method: "POST",
      body: JSON.stringify({ name, paths }),
    }),
  addToFilePlaylist: (id: string, paths: string[]) =>
    request<{ id: string; name: string; added: number; count: number }>(
      `/api/files/playlists/${encodeURIComponent(id)}/add`,
      { method: "POST", body: JSON.stringify({ paths }) }
    ),
  updateFilePlaylist: (
    id: string,
    patch: { name?: string; paths?: string[]; shuffle?: boolean; loop?: boolean }
  ) =>
    request<{ id: string }>(`/api/files/playlists/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteFilePlaylist: (id: string) =>
    request<{ ok: boolean }>(`/api/files/playlists/${encodeURIComponent(id)}`, { method: "DELETE" }),
  playFilePlaylist: (id: string, start?: number) =>
    request<PlayerStatus["player"]>(`/api/play/file-playlist/${encodeURIComponent(id)}${start === undefined ? "" : `?start=${start}`}`, {
      method: "POST",
    }),
  filesBrowse: (source: string, path = "") =>
    request<BrowseResult>(
      `/api/files/browse?source=${encodeURIComponent(source)}&path=${encodeURIComponent(path)}`
    ),
  filesAddDrive: (body: AddDrivePayload) =>
    request<{ ok: boolean; id: string; label: string }>("/api/files/drives", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  filesMountDrive: (id: string) =>
    request<{ ok: boolean; mounted: boolean }>(
      `/api/files/drives/${encodeURIComponent(id)}/mount`,
      { method: "POST" }
    ),
  filesRemoveDrive: (id: string) =>
    request<{ ok: boolean; removed: string }>(
      `/api/files/drives/${encodeURIComponent(id)}`,
      { method: "DELETE" }
    ),
  eqEnabled: (enabled: boolean) =>
    request("/api/eq/enabled", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    }),
  eqPreset: (presetId: string) =>
    request(`/api/eq/preset/${encodeURIComponent(presetId)}`, {
      method: "PUT",
    }),
  eqCustom: (bands: number[]) =>
    request("/api/eq/custom", {
      method: "PUT",
      body: JSON.stringify({ bands }),
    }),
  fmtx: () => request<FmTxState>("/api/fmtx"),
  fmtxMeters: () => request<FmTxMeters>("/api/fmtx/meters"),
  fmtxUpdate: (patch: Partial<FmTxSettings>) =>
    request<FmTxState>("/api/fmtx", { method: "PUT", body: JSON.stringify(patch) }),
  fmtxPower: (on: boolean, acceptNotice = false) =>
    request<FmTxState>("/api/fmtx/power", {
      method: "POST",
      body: JSON.stringify({ on, accept_notice: acceptNotice }),
    }),
  codec: () => request<CodecZeroState>("/api/codec"),
  codecUpdate: (patch: Partial<CodecZeroSettings>) =>
    request<CodecZeroState>("/api/codec", { method: "PUT", body: JSON.stringify(patch) }),
  codecPlay: (input: CodecInput) =>
    request<CodecZeroState>("/api/codec/play", { method: "POST", body: JSON.stringify({ input }) }),
  codecStop: () => request<CodecZeroState>("/api/codec/stop", { method: "POST" }),
  ledMatrix: () => request<LedMatrixState>("/api/ledmatrix"),
  ledMatrixUpdate: (patch: { layout?: MatrixLayout; brightness?: number; rotation?: number }) =>
    request<LedMatrixState>("/api/ledmatrix", { method: "PUT", body: JSON.stringify(patch) }),
  ledMatrixPower: (on: boolean) =>
    request<LedMatrixState>("/api/ledmatrix/power", { method: "POST", body: JSON.stringify({ on }) }),
  lcdPlate: () => request<LcdPlateState>("/api/lcdplate"),
  lcdPlateUpdate: (patch: Partial<Record<LcdSetting, string>>) =>
    request<LcdPlateState>("/api/lcdplate", { method: "PUT", body: JSON.stringify(patch) }),
  lcdPlatePower: (on: boolean) =>
    request<LcdPlateState>("/api/lcdplate/power", { method: "POST", body: JSON.stringify({ on }) }),
  inky: () => request<InkyState>("/api/inky"),
  inkyUpdate: (patch: { layout?: string; rotation?: number; refresh_min?: number }) =>
    request<InkyState>("/api/inky", { method: "PUT", body: JSON.stringify(patch) }),
  inkyPower: (on: boolean) =>
    request<InkyState>("/api/inky/power", { method: "POST", body: JSON.stringify({ on }) }),
  restream: () => request<RestreamState>("/api/restream"),
  restreamUpdate: (patch: Partial<RestreamSettings> & { password?: string }) =>
    request<RestreamState>("/api/restream", { method: "PUT", body: JSON.stringify(patch) }),
  hdmi: () => request<HdmiState>("/api/hdmi"),
  hdmiUpdate: (patch: HdmiPatch) =>
    request<HdmiState>("/api/hdmi", { method: "PUT", body: JSON.stringify(patch) }),
  usbAudio: () => request<UsbAudioState>("/api/usb-audio"),
  usbAudioUpdate: (patch: UsbAudioPatch) =>
    request<UsbAudioState>("/api/usb-audio", { method: "PUT", body: JSON.stringify(patch) }),
  outputs: () => request<OutputsState>("/api/outputs"),
  outputsUpdate: (patch: OutputsPatch) =>
    request<OutputsState>("/api/outputs", { method: "PUT", body: JSON.stringify(patch) }),
  outputsTest: () => request<{ running: boolean }>("/api/outputs/test", { method: "POST" }),
  playLast: () => request<{ resumed: boolean }>("/api/play/resume", { method: "POST" }),
  btAdapter: () => request<BtAdapterState>("/api/bt/adapter"),
  setBtAdapter: (adapter: "onboard" | "dongle") =>
    request<BtAdapterState>("/api/bt/adapter", { method: "PUT", body: JSON.stringify({ adapter }) }),
  usbEject: () => request<{ ok: boolean; stopped: boolean }>("/api/usb/eject", { method: "POST" }),
  btPower: (on: boolean) =>
    request<BtStatus>("/api/bt/power", { method: "POST", body: JSON.stringify({ on }) }),
  btConnect: (mac?: string) =>
    request("/api/bt/connect", {
      method: "POST",
      body: JSON.stringify(mac ? { mac } : {}),
    }),
  btDevices: () => request<BtDevice[]>("/api/bt/devices"),
  btScan: (seconds = 12) =>
    request<{ ok: boolean; devices: BtDevice[]; seconds: number }>(
      `/api/bt/scan?seconds=${seconds}`,
      { method: "POST" }
    ),
  btScanStart: (seconds = 25) =>
    request<{ ok: boolean; seconds: number; already?: boolean }>(
      `/api/bt/scan/start?seconds=${seconds}`,
      { method: "POST" }
    ),
  btPair: (mac: string) =>
    request("/api/bt/pair", {
      method: "POST",
      body: JSON.stringify({ mac }),
    }),
  btUnpair: (mac: string) =>
    request("/api/bt/unpair", {
      method: "POST",
      body: JSON.stringify({ mac }),
    }),
  btSetPrimary: (mac: string) =>
    request("/api/bt/primary", {
      method: "POST",
      body: JSON.stringify({ mac }),
    }),
  btSelectCodec: (codec: string, mac?: string) =>
    request("/api/bt/codec", {
      method: "POST",
      body: JSON.stringify({ codec, mac }),
    }),
  networkStatus: () => request<NetworkStatus>("/api/network/status"),
  networkAddWifi: (ssid: string, password: string) =>
    request<{ ok: boolean; message?: string }>("/api/network/wifi", {
      method: "POST",
      body: JSON.stringify({ ssid, password }),
    }),
  networkCaptiveStart: () =>
    request<{ ok: boolean; ssid?: string; ip?: string }>(
      "/api/network/captive/start",
      { method: "POST" }
    ),
  networkCaptiveStop: () =>
    request<{ ok: boolean }>("/api/network/captive/stop", { method: "POST" }),
  ethernet: () => request<EthernetStatus>("/api/network/ethernet"),
  ethernetApply: (cfg: EthernetConfig) =>
    request<{ ok: boolean; revert_s: number; new_address: string | null }>("/api/network/ethernet", {
      method: "PUT",
      body: JSON.stringify(cfg),
    }),
  ethernetConfirm: () => request<{ ok: boolean }>("/api/network/ethernet/confirm", { method: "POST" }),
  ethernetRevert: () => request<{ ok: boolean }>("/api/network/ethernet/revert", { method: "POST" }),
  networkForgetWifi: (id: string) =>
    request<{ ok: boolean; removed: string }>(
      `/api/network/wifi/${encodeURIComponent(id)}`,
      { method: "DELETE" }
    ),
  shutdown: () =>
    request<{ status: string }>("/api/system/shutdown", { method: "POST" }),
  diag: async () => {
    const res = await fetch("/api/system/diag");
    if (!res.ok) throw new Error(errorMessage(await res.text(), "Diagnostics failed"));
    return res.text();
  },
};