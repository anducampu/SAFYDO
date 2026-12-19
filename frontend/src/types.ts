export interface Stream {
  id: string;
  name: string;
  url: string;
  genre: string;
  category: string;
  favorite?: boolean;
  disabled?: boolean;
  homepage?: string;
  /** File name under /api/logos/ (content-addressed). */
  logo?: string;
  /** "#rrggbb" chosen in the editor; overrides the genre colour. */
  color?: string;
  /** Read from the stream itself when it is added or checked: "MP3", "HE-AAC", "OPUS"… */
  codec?: string;
  /** kbps */
  bitrate?: number;
  /** Hz */
  sample_rate?: number;
  /** UTC, "2026-12-17T10:20:30Z"; absent on stations older than this field. */
  added_at?: string;
}

export interface ProbeCandidate {
  url: string;
  name: string | null;
  genre: string | null;
  homepage: string | null;
  format: string | null;
  bitrate: number | null;
  logo_hint?: string | null;
  live?: boolean;
}

export interface ProbeResult {
  streams: ProbeCandidate[];
  title: string | null;
  homepage: string | null;
  error: string | null;
}

export interface LogoBatchStatus {
  running: boolean;
  total: number;
  done: number;
  found: number;
  missing: string[];
  current: string | null;
}

export interface WebAuthStatus {
  enabled: boolean;
  username: string;
  /** On with the built-in password ("safydo"). */
  default_password: boolean;
}

export type MqttGroup =
  | "playback" | "sources" | "volume" | "sound" | "radio"
  | "bluetooth" | "recording" | "query" | "system" | "api";

/** Settings → MQTT (GET /api/mqtt). The password is never sent back. */
export interface MqttSettings {
  enabled: boolean;
  host: string;
  port: number;
  transport: "tcp" | "websockets";
  ws_path: string;
  security: "none" | "tls" | "tls_insecure";
  tls_version: "auto" | "1.2" | "1.3";
  protocol: "3.1" | "3.1.1" | "5";
  username: string;
  client_id: string;
  base_topic: string;
  qos: 0 | 1 | 2;
  retain: boolean;
  keepalive: number;
  format: "json" | "text" | "csv";
  state_topics: boolean;
  status_interval: number;
  commands: Record<MqttGroup, boolean>;
  /** Home Assistant MQTT discovery: SAFYDO appears in HA as a device. */
  ha_discovery: boolean;
  ha_prefix: string;
  password_set: boolean;
  effective_base_topic: string;
  effective_client_id: string;
  tls_files: { ca: boolean; cert: boolean; key: boolean };
  groups: Record<MqttGroup, string>;
  catalogue: { name: string; group: MqttGroup; help: string; args: string }[];
  paho: string | null;
  status: {
    state: "disabled" | "connecting" | "connected" | "error";
    detail: string;
    since: number;
    received: number;
    published: number;
    refused: number;
    last_command: { cmd: string; ok: boolean; detail: string; at: number } | null;
  };
}

export type MqttUpdate = Partial<
  Omit<MqttSettings, "password_set" | "effective_base_topic" | "effective_client_id" | "tls_files" | "groups" | "catalogue" | "paho" | "status">
> & { password?: string; clear_password?: boolean };

export interface StreamCheckResult {
  id: string;
  name: string;
  url: string;
  ok: boolean;
  reason: string | null;
  disabled: boolean;
}

export interface StreamCheckStatus {
  running: boolean;
  total: number;
  done: number;
  /** Stations whose codec, bitrate and sample rate the last pass stored. */
  details?: number;
  results: StreamCheckResult[];
  checked_at: number | null;
}

export interface DiskUsage {
  label: string;
  path: string;
  total: number;
  used: number;
  free: number;
}

export interface SystemResources {
  cpu: {
    percent: number | null;
    cores: number | null;
    load: number[] | null;
    freq_mhz: number | null;
    freq_max_mhz: number | null;
  };
  temperature_c: number | null;
  memory: {
    total: number;
    available: number;
    used: number;
    swap_total: number;
    swap_used: number;
    backend_rss: number | null;
  };
  disks: DiskUsage[];
  throttle: {
    raw: string;
    under_voltage: boolean;
    throttled: boolean;
    under_voltage_since_boot: boolean;
    throttled_since_boot: boolean;
  } | null;
  uptime_s: number | null;
}

export interface TrackInfo {
  title?: string;
  /** The stream's own name (icy-name). */
  station?: string;
  description?: string;
  bitrate_kbps?: number;
  genres?: string[];
  listeners?: number;
  format?: string;
  sample_rate?: number;
  channels?: number;
}

export interface SpectrumStatus {
  bands: number[];
  freqs?: number[];
  active?: boolean;
  input?: InputLevel | null;
}

/** Lightweight 20 Hz WS frame between 1 Hz full-status frames. */
export interface SpectrumFrame {
  type: "spectrum";
  bands: number[];
  /** The Codec Zero live input's meter, while one plays. */
  input?: InputLevel | null;
}

/** What is plugged into line in: sets the gain stages and filters. */
export type LineInType = "line" | "phone" | "phono";

/** dBFS per channel [left, right], from scripts/codec_meter.py. */
export interface InputLevel {
  input: CodecInput;
  stale: boolean;
  peak?: [number, number];
  rms?: [number, number];
  clip?: boolean;
}

export interface MpvStatus {
  running: boolean;
  idle: boolean;
  paused?: boolean;
  volume?: number;
  title?: string;
  path?: string;
  position?: number;
  duration?: number;
  seekable?: boolean;
  /** Seekable spans in the demuxer cache; on a live stream, the rewind window. */
  cache_ranges?: [number, number][];
  playlist_pos?: number | null;
  playlist_count?: number | null;
  track_info?: TrackInfo;
}

export interface SavedState {
  source?: string;
  url?: string;
  path?: string;
  meta?: {
    name?: string;
    genre?: string;
    filename?: string;
    link_id?: string;
    platform?: string;
    playlist_id?: string;
    color?: string;
    /** A folder playing as a queue (source "usb_folder"). */
    folder_source?: string;
    folder_path?: string;
    recursive?: boolean;
    shuffle?: boolean;
    loop?: boolean;
    count?: number;
  };
  updated_at?: string;
}

// Live radio numbers for the connected link. rssi_golden is deliberately not
// called dBm: on BR/EDR it is dB above/below the receiver's golden receive
// range, so 0 is "comfortably in range" and small negatives are normal.
export interface BtLinkSignal {
  quality?: number | null;
  quality_pct?: number | null;
  rssi_golden?: number | null;
  // AFH: channels of 79 the link still hops over. Low = crowded 2.4 GHz band.
  channels?: number | null;
  channels_total?: number | null;
}

// What bt_watchdog.sh last concluded. It deliberately never fails its unit — a
// unit stuck in `failed` would poison the "zero failed units" health check — so
// the UI is where an unrecoverable controller gets to say so.
export interface BtWatchdog {
  rebind_viable?: "yes" | "no" | "unknown";
  reboot_enabled?: boolean;
  verdict?: string;
  at?: string;
  last_event?: string;
  last_event_at?: string;
  wedged?: boolean;
  stuck?: boolean;
}

export interface BtStatus {
  /** false = switched off by the user (radio blocked, adapter off). */
  enabled?: boolean;
  connected?: boolean;
  signal?: BtLinkSignal | null;
  codec?: string;
  bitrate?: string;
  device?: string;
  mac?: string;
  device_codecs?: string[];
  pi_codecs?: string[];
  best_codec?: string;
  is_best_quality?: boolean;
  /** Measured unable to sustain SBC-XQ; runs standard SBC (retry from the UI). */
  xq_denied?: boolean;
  sample_rate?: number | null;
  watchdog?: BtWatchdog;
}

export interface BtDevice {
  mac: string;
  name: string;
  paired: boolean;
  connected: boolean;
  trusted?: boolean;
  primary?: boolean;
  audio?: boolean;
  unnamed?: boolean;
  icon?: string | null;
  rssi?: number | null;
  last_connected?: string | null;
}

export interface AudioCheck {
  ok?: boolean;
  failures?: string[];
  warnings?: string[];
}

export type TunerBoard = "dabboard" | "si4705";

/** GET_REV of a Si4705/06 module (empty for the DABBoard). */
export interface TunerChip {
  part?: string;
  firmware?: string;
  component?: string;
  chip_rev?: string;
}

export type RadioState =
  | "unsupported"
  | "not_fitted"
  | "disabled"
  | "setup_needed"
  | "reboot_required"
  | "not_detected"
  | "ready"
  | "playing";

export interface GpioSummary {
  detected: { id: string; label: string }[];
  active: string | null;
  blinkt_offered: boolean;
  fmtx_offered?: boolean;
  tuner_probe: boolean | null;
  tuner_board?: TunerBoard | null;
  tuner_chip?: TunerChip;
  scanned_at: number;
  retired?: { board: TunerBoard; label: string; at: number } | null;
  reboot_frees?: TunerBoard | null;
}

export interface RadioSetupStatus {
  phase: "idle" | "fetching" | "licence" | "installing" | "done" | "error";
  licence: string;
  error: string;
  tools_present: boolean;
  fitted: boolean | null;
  state: RadioState;
}

export interface RadioSignal {
  frequency_khz?: number;
  rssi?: number;
  snr?: number;
  valid?: number;
  multipath?: number;
  rds_sync?: number;
  /** Si4705: stereo blend in % (0 mono, 100 full stereo); 0 without a pilot. */
  stereo?: number;
}

export interface RdsData {
  pi: string;
  country_code: string;
  coverage: string;
  programme_ref: number | null;
  callsign: string;
  ps: string;
  rt: string;
  pty: number | null;
  pty_name: string;
  ptyn: string;
  tp: boolean | null;
  ta: boolean | null;
  music: boolean | null;
  di: { stereo?: boolean; artificial_head?: boolean; compressed?: boolean; dynamic_pty?: boolean };
  af: number[];
  af_lf_mf: number[];
  af_announced: number;
  ecc: string;
  language: string;
  pin: string;
  clock: string;
  oda: { group: string; aid: string; name: string }[];
  rt_plus: Record<string, string>;
  eon: { pi: string; ps: string; af: number[]; pty_name: string; ta: boolean | null }[];
  groups: Record<string, number>;
  total_groups: number;
}

export interface RadioSummary {
  state: RadioState;
  tuner?: TunerBoard;
  tuner_label?: string;
  /** Top of the chip's multipath scale: 255 on the Si4688, 100 on the Si4705. */
  multipath_max?: number;
  listening: boolean;
  frequency_khz: number;
  name: string;
  signal: RadioSignal;
  mono: boolean;
  radio_text: string;
  rds: RdsData | null;
  error: string;
}

export interface RadioStatus extends RadioSummary {
  presets: { name: string; frequency_khz: number }[];
  stations: { frequency_khz: number; rssi: number; snr: number }[];
  scan: { running: boolean; progress: number; found: number };
  band: { min_khz: number; max_khz: number; step_khz: number };
}

export interface PlayerStatus {
  hostname?: string;
  audio_check?: AudioCheck;
  spectrum?: SpectrumStatus;
  radio?: RadioSummary | null;
  player: {
    mpv: MpvStatus;
    saved: SavedState;
    eq: {
      id: string;
      name?: string;
      enabled?: boolean;
      eq_applied?: boolean;
      bands?: number[];
      band_freqs?: number[];
    };
    volume_config: number;
    /** FM transmitter on: mpv is a fixed 100; the slider is volume_config. */
    volume_split?: boolean;
    /** Mute all (every output, mpv's own mute). */
    muted?: boolean;
    volume_follow_hardware?: boolean;
    hw_volume?: number | null;
    speaker_ignores_volume?: boolean;
    /** false = connected speaker has no remote (AVRCP) volume at all. */
    speaker_remote_volume?: boolean | null;
    usb_mount: string;
    usb_mounted: boolean;
    live?: boolean;
    rewind_minutes?: number;
    live_lead_s?: number;
    recording?: RecordingStatus;
  };
  bluetooth: BtStatus;
  primary_mac?: string;
}

export interface UsbTrack {
  path: string;
  name: string;
  relative: string;
}

export type FileSourceType = "usb" | "smb" | "nfs";

export interface FileSource {
  id: string;
  label: string;
  type: FileSourceType;
  host?: string;
  share?: string;
  path: string;
  mounted: boolean;
}

export interface FolderEntry {
  name: string;
  rel: string;
}

export interface FileEntry {
  name: string;
  rel: string;
  path: string;
}

export interface BrowseResult {
  source: string;
  path: string;
  parent: string | null;
  dirs: FolderEntry[];
  files: FileEntry[];
}

export type PanelId = "radio" | "stations" | "links" | "files";

export interface FileSearchResult {
  name: string;
  rel: string;
  path: string;
  /** Folder below the one searched ("" = that folder itself). */
  folder: string;
}

export interface FileSearchResponse {
  query: string;
  results: FileSearchResult[];
  total: number;
  truncated: boolean;
  /** The drive held more than the index takes: some files are not searched. */
  partial_index?: boolean;
  ms?: number;
}

export interface FilePlaylistEntry {
  path: string;
  name: string;
  /** The folder the file sits in, to tell same-named files apart. */
  folder: string;
  /** False when the drive holding it is not plugged in or mounted now. */
  available: boolean;
}

export interface FilePlaylist {
  id: string;
  name: string;
  entries: FilePlaylistEntry[];
  shuffle: boolean;
  loop: boolean;
  created_at: number;
}

export interface AddDrivePayload {
  type: "smb" | "nfs";
  host: string;
  share: string;
  label?: string;
  username?: string;
  password?: string;
  domain?: string;
  options?: string;
}

export interface SavedNetwork {
  id: string;
  ssid: string;
}

export interface NetworkLink {
  iface: string | null;
  type: "wifi" | "ethernet" | "usb-gadget" | null;
  gateway: string | null;
  ip4: string | null;
}

export interface EthernetConfig {
  mode: "dhcp" | "static";
  address: string | null;
  prefix: number | null;
  gateway: string | null;
  dns: string[];
}

export interface EthernetStatus {
  available: boolean;
  iface?: string | null;
  managed?: boolean;
  config?: EthernetConfig;
  // Set while a change waits for "Keep" (it reverts by itself at the deadline).
  pending?: { new: EthernetConfig; deadline: number; seconds_left: number } | null;
  revert_s?: number;
}

export interface NetworkStatus {
  captive_portal: boolean;
  ethernet_priority: boolean;
  hostname?: string;
  mdns?: string;
  ssid?: string | null;
  ip4?: string | null;
  gateway?: string | null;
  dns?: string[];
  wifi_signal?: number | null;
  wifi_dbm?: number | null;
  saved_networks?: SavedNetwork[];
  online?: boolean;
  priority?: unknown;
  link?: NetworkLink;
  wifi_present?: boolean;
  ip_method?: string | null;
}

export interface SourceInfo {
  id: string;
  label: string;
  enabled: boolean;
  needs_config: boolean;
  configured: boolean;
}

export interface DiscoverStation {
  id: string;
  name: string;
  url: string;
  genre: string;
  bitrate?: number | null;
  homepage?: string | null;
  favicon?: string | null;
  country?: string | null;
  source: string;
  /** false: a finite track (Jamendo), true/absent: a broadcast. */
  live?: boolean | null;
}

export interface DeviceConfig {
  hostname: string;
  mdns: string;
  resume_on_boot: boolean;
  rewind_minutes?: number;
  modules?: { links: boolean; files: boolean; recordings: boolean };
  /** The source panels from the top of the page. */
  panel_order?: PanelId[];
  recording?: RecordingSettings;
  /** Back-buffer budget set for what is playing now, and the rate it is based on. */
  rewind_bytes?: number;
  rewind_kbps?: number | null;
  rewind_rate_source?: "measured" | "declared" | "fallback";
  rewind_effective_minutes?: number | null;
  autoconnect_strategy: string;
  wedge_reboot?: boolean;
  wedge_rebind_viable?: "yes" | "no" | "unknown";
  streams_version?: string | null;
  streams_count?: number;
  leds_enabled?: boolean;
  leds_brightness?: number;
  leds_available?: boolean;
  leds_error?: string;
  leds_fitted?: boolean;
  radio_enabled?: boolean;
  radio_state?: RadioState;
  radio_fitted?: boolean | null;
  radio_tools?: boolean;
  radio_board?: TunerBoard;
  radio_chip?: TunerChip;
  gpio?: GpioSummary;
  radio_resume_on_boot?: boolean;
  radio_rds_region?: "E" | "U";
  sources?: SourceInfo[];
}

export interface StreamInput {
  name: string;
  url: string;
  genre: string;
  category: string;
  favorite: boolean;
  homepage?: string;
}
export interface WebLink {
  id: string;
  url: string;
  platform: string;
  title: string;
  uploader: string;
  duration?: number | null;
  thumbnail?: string | null;
  playlist_count?: number | null;
  is_live?: boolean;
  added_at: number;
}

export interface WebLinksResponse {
  ytdl: boolean;
  ytdl_version: string | null;
  platforms: Record<string, string>;
  links: WebLink[];
  /** Platforms with saved account cookies (never the content). */
  cookies: Record<string, { saved_at: number }>;
  playlists: WebLinkPlaylist[];
}

export interface WebLinkPlaylist {
  id: string;
  name: string;
  /** Play order. */
  link_ids: string[];
  shuffle: boolean;
  loop: boolean;
  created_at: number;
}

export interface StreamSettings {
  retries: number;
  reconnect_delay_max: number;
  cache_secs: number;
  rebuffer_secs: number;
  prebuffer_on_start: boolean;
  timeout_secs: number;
  user_agent: string;
  output_buffer: number;
}

export interface StreamSettingsResponse extends StreamSettings {
  defaults: StreamSettings;
  /** false on ffmpeg < 7 (Bookworm): the retry limit cannot be enforced. */
  retries_supported: boolean;
}

export type RecordingFormat = "mp3" | "opus" | "flac" | "original";

export interface RecordingSettings {
  format: RecordingFormat;
  mp3_bitrate: number;
  opus_bitrate: number;
  flac_level: number;
  location: "auto" | "usb" | "sd";
  max_minutes: number;
}

export interface RecordingStatus {
  active: boolean;
  error?: string | null;
  label?: string;
  file?: string;
  format?: RecordingFormat;
  quality?: string;
  elapsed?: number;
  bytes?: number;
  max_minutes?: number;
}

export interface Recording {
  id: string;
  name: string;
  file: string;
  location: "usb" | "sd";
  format: string;
  quality?: string | null;
  label?: string | null;
  duration?: number | null;
  bytes: number;
  created_at: number;
}

export interface RecordingsResponse {
  status: RecordingStatus;
  items: Recording[];
  settings: RecordingSettings;
  target_dir: string | null;
  usb_available: boolean;
  space: Record<string, { free: number; total: number }>;
}

export interface FmTxSettings {
  on_boot: boolean;
  frequency_mhz: number;
  power: number;
  ppm: string;
  deviation: number;
  preemph: "eu" | "us" | "off";
  stereo: "auto" | "stereo" | "mono";
  pilot: number;
  rds: boolean;
  rds_level: number;
  ps: string;
  pi: string;
  pty: number;
  rt_mode: "now_playing" | "fixed" | "off";
  rt: string;
  gain_db: number;
  /** Input volume 0-100 %, on top of gain_db; the main volume never reaches FM. */
  volume: number;
  limiter: boolean;
  cutoff: number;
  notice_accepted_at: string;
}

export interface FmTxState {
  installed: boolean;
  unavailable: string;
  on: boolean;
  running: boolean;
  path: "tap" | "alone" | "unknown" | null;
  meters: {
    seconds?: number;
    rate?: number;
    peak_deviation_khz?: number;
    mpx_power_dbr?: number;
    limiter_db?: number;
    clipped?: number;
    audio_underruns?: number;
    output_underruns?: number;
    crystal_ppm?: number;
  };
  error: string;
  settings: FmTxSettings;
  pty_names: string[];
  offered: boolean;
  refusal: string;
  notice: string;
}

export interface FmTxMeters {
  input: {
    t: number;
    peak_dbfs: [number, number];
    clipped: number;
    clipped_total: number;
    dropped_ms: number;
    buffered_ms: number;
    reader: boolean;
    rate: number;
  } | null;
  output: {
    peak_deviation_khz?: number;
    mpx_power_dbr?: number;
    limiter_db?: number;
    hf_limiter_db?: number;
    clipped?: number;
    audio_underruns?: number;
    output_underruns?: number;
    audio_buffer?: [number, number];
    crystal_ppm?: number;
  } | null;
}

/** Raspberry Pi Codec Zero (docs/codec-zero.md). Levels in dB. */
export interface CodecZeroSettings {
  line_out: boolean;
  speaker: boolean;
  line_in: boolean;
  mic: boolean;
  line_out_db: number;
  speaker_db: number;
  line_in_db: number;
  mic_db: number;
  line_in_type: LineInType;
  line_in_agc: boolean;
  mic_agc: boolean;
  agc_target_db: number;
  agc_max_gain_db: number;
  line_out_pan: number;
  speaker_channel: SpeakerChannel;
  speaker_channel_line_out: SpeakerChannel;
  leds: boolean;
  led_brightness: number;
  button_single: ButtonAction;
  button_double: ButtonAction;
  button_long: ButtonAction;
}

export type ButtonAction =
  | "none"
  | "play_pause"
  | "next_station"
  | "prev_station"
  | "next_favorite"
  | "mute"
  | "volume_up"
  | "volume_down"
  | "bluetooth"
  | "together"
  | "line_out"
  | "speaker"
  | "line_in"
  | "mic"
  | "leds"
  | "shutdown";

export type CodecInput = "line_in" | "mic";
export type SpeakerChannel = "mix" | "left" | "right";

/** Sound Processing: every output with its level and balance (docs/codec-zero.md). */
export interface OutputsState {
  mode: "together" | "wired" | "bluetooth" | "none";
  together: boolean;
  together_possible: boolean;
  wired_delay_ms: number;
  delay_range: { min: number; max: number };
  bt_delay_ms: number;
  bt_delay_range: { min: number; max: number };
  wired_volume: number;
  bluetooth: {
    connected: boolean;
    name: string;
    playing: boolean;
    volume: number | null;
    remote_volume: boolean | null;
    pan: number;
  };
  line_out: { present: boolean; on: boolean; db: number; range: { min: number; max: number; step: number }; pan: number };
  speaker: {
    present: boolean;
    on: boolean;
    db: number;
    range: { min: number; max: number; step: number };
    channel: SpeakerChannel;
    channel_line_out: SpeakerChannel;
    channel_effective: SpeakerChannel;
  };
  usb: UsbAudioState;
  tap: {
    latency_ms?: number;
    target_ms?: number;
    asked_ms?: number;
    floor_ms?: number;
    underruns?: number;
    playing?: boolean;
    error?: string;
  } | null;
  error: string;
}

export interface OutputsPatch {
  together?: boolean;
  wired_delay_ms?: number;
  bt_delay_ms?: number;
  bt_pan?: number;
  bt_volume?: number;
  line_out_db?: number;
  line_out_pan?: number;
  speaker_db?: number;
  speaker_channel?: SpeakerChannel;
  speaker_channel_line_out?: SpeakerChannel;
  usb_db?: number;
  usb_pan?: number;
}

export interface UsbAudioPatch {
  enabled?: boolean;
  device?: string;
  rate?: number;
  bits?: number;
}

/** USB sound card as an output (docs/usb-audio.md). */
export interface UsbAudioState {
  cards: { usbid: string; name: string; formats: { format: string; bits: number; rates: number[] }[] }[];
  enabled: boolean;
  /** USB id (vendor:product) of the chosen card; "" = none chosen yet. */
  device: string;
  present: boolean;
  playing: boolean;
  name: string;
  db: number;
  /** null: the card has no volume control of its own. */
  range: { min: number; max: number; step: number } | null;
  pan: number;
  can_pan: boolean;
  /** Hz while the card plays alone; 0 = the stream's own rate. */
  rate: number;
  /** 0 = the deepest the card has. */
  bits: number;
  /** What the card runs at this moment; null while silent. */
  now: { rate: number; bits: number | null } | null;
  error: string;
}

export interface CodecZeroState {
  present: boolean;
  card: string | null;
  settings: CodecZeroSettings;
  ranges: Record<
    "line_out_db" | "speaker_db" | "line_in_db" | "mic_db" | "agc_target_db" | "agc_max_gain_db",
    { min: number; max: number; step: number }
  >;
  output_active: boolean;
  listening: CodecInput | null;
  error: string;
  leds?: { enabled: boolean; green: number; red: number; button: boolean; last_press: string; error: string };
}
