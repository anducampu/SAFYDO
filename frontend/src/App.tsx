import { Coffee, Github, Globe, Radio, Settings, Wifi, WifiOff, X } from "lucide-react";
import { Fragment, Suspense, useEffect, useRef, useState } from "react";
import { api } from "./api/client";
import type { DeviceConfig, PanelId } from "./types";
import { AudioCheckBanner } from "./components/AudioCheckBanner";
import { BluetoothPanel } from "./components/BluetoothPanel";
import { NetworkPanel } from "./components/NetworkPanel";
import { EqPanel } from "./components/EqPanel";
import { FilesBrowser } from "./components/FilesBrowser";
import { NowPlaying } from "./components/NowPlaying";
import { RadioPanel } from "./components/RadioPanel";
import { CodecInputsPanel } from "./components/CodecZero";
import type { SettingsTab } from "./components/SettingsModal";
import { SleepAlarm, TimerIcons } from "./components/SleepAlarm";
import { RecordingNow, ScheduleIcon } from "./components/RecordingNow";
import { StreamBrowser } from "./components/StreamBrowser";
import { LinksPanel } from "./components/LinksPanel";
import { SongsPanel } from "./components/SongsPanel";
import { RecordingsPanel } from "./components/RecordingsPanel";
import { RestreamIcon } from "./components/Restream";
import { HealthIcons } from "./components/Health";
import { TransportControls } from "./components/TransportControls";
import { VolumeSlider } from "./components/VolumeSlider";
import { usePlayerStatus } from "./hooks/usePlayerStatus";
import { lazyPart } from "./lib/lazyPart";

// Settings is a third of the page's code and rarely the reason to open it.
const settings = lazyPart(() => import("./components/SettingsModal").then((m) => ({ default: m.SettingsModal })));
const radioSetup = lazyPart(() => import("./components/RadioSetupDialog").then((m) => ({ default: m.RadioSetupDialog })));

export default function App() {
  const { status, connected, error, refresh, bandsRef, inputLevelRef } = usePlayerStatus();
  const [showSettings, setShowSettings] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab | undefined>(undefined);
  /** Without a tab: the one last open. */
  const openSettings = (tab?: SettingsTab) => {
    setSettingsTab(tab);
    setShowSettings(true);
  };
  // Fetched once the page stands, so it still opens at once; kept after the
  // first opening, like the drafts in it.
  const [settingsUsed, setSettingsUsed] = useState(false);
  useEffect(() => {
    if (showSettings) setSettingsUsed(true);
  }, [showSettings]);
  useEffect(() => {
    const t = window.setTimeout(settings.preload, 3000);
    return () => window.clearTimeout(t);
  }, []);
  const player = status?.player;

  // The other box's stations just arrived: the open list reloads.
  const synced = status?.stations_synced;
  const lastSynced = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (synced === undefined) return;
    if (lastSynced.current !== undefined && synced && synced !== lastSynced.current) {
      window.dispatchEvent(new Event("safydo:streams-changed"));
    }
    lastSynced.current = synced;
  }, [synced]);
  const eqEnabled = Boolean(player?.eq.enabled);
  // Optional panels (Settings -> General -> Modules); shown until told otherwise.
  const [modules, setModules] = useState<NonNullable<DeviceConfig["modules"]>>({ links: true, files: true, recordings: true, songs: true });
  // Source panels in the user's order (Settings -> General -> Panel order).
  const [panelOrder, setPanelOrder] = useState<PanelId[]>(["radio", "stations", "links", "files"]);
  // A detected DABBoard without its driver: offer the setup once per browser.
  const [tunerNeedsSetup, setTunerNeedsSetup] = useState(false);
  const [tunerNoticeHidden, setTunerNoticeHidden] = useState(
    () => localStorage.getItem("safydo.radioSetupNotice") === "hidden",
  );
  const [showRadioSetup, setShowRadioSetup] = useState(false);
  useEffect(() => {
    const load = () =>
      api
        .getConfig()
        .then((c) => {
          if (c.modules) setModules(c.modules);
          if (c.panel_order?.length) setPanelOrder(c.panel_order);
          setTunerNeedsSetup(
            c.radio_fitted === true &&
              c.radio_board !== "si4705" &&
              !c.radio_tools &&
              (c.radio_state === "disabled" || c.radio_state === "setup_needed"),
          );
        })
        .catch(() => {});
    void load();
    window.addEventListener("safydo:config-changed", load);
    return () => window.removeEventListener("safydo:config-changed", load);
  }, []);

  return (
    <div className="min-h-dvh bg-ink">
      {/* ambient glow */}
      <div
        aria-hidden
        className="pointer-events-none fixed inset-x-0 top-0 h-64"
        style={{
          background:
            "radial-gradient(60% 100% at 50% 0%, var(--accent-glow) 0%, transparent 70%)",
        }}
      />
      <div className="relative mx-auto max-w-6xl px-4 pb-10 pt-5 sm:px-6 lg:px-8">
        <header className="relative z-20 mb-5 flex items-center justify-between">
          <div>
            <p className="font-display text-[10px] uppercase tracking-[0.3em] text-mist">
              {status?.player ? `${status.hostname || "safydo"}.local` : "connecting…"}
            </p>
            <h1 className="font-display text-xl font-bold tracking-tight">Safydo</h1>
          </div>
          <div className="flex items-center gap-2">
            <HealthIcons alerts={status?.health} onOpen={openSettings} />
            <RestreamIcon restream={status?.restream} onOpen={() => openSettings("restream")} />
            <ScheduleIcon schedules={status?.schedules} onOpen={() => openSettings("utilities")} />
            <TimerIcons timers={status?.timers} onOpen={() => openSettings("utilities")} />
            <span
              className={`flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[11px] font-medium ${
                connected ? "bg-white/5 text-[var(--accent)]" : "bg-white/5 text-mist"
              }`}
            >
              {connected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
              {connected ? "Live" : "Reconnecting"}
            </span>
            <button
              type="button"
              onClick={() => openSettings()}
              className="rounded-full bg-white/5 p-2 text-mist transition-colors hover:text-white"
              aria-label="Settings"
            >
              <Settings className="h-4 w-4" />
            </button>
          </div>
        </header>

        {error && (
          <p className="mb-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-2 text-sm text-red-200">
            {error}
          </p>
        )}

        <AudioCheckBanner check={status?.audio_check} />

        {tunerNeedsSetup && !tunerNoticeHidden && (
          <div className="mt-3 flex items-center gap-3 rounded-xl border border-[var(--accent)]/40 bg-white/5 px-4 py-3 text-sm">
            <Radio className="h-4 w-4 shrink-0 text-[var(--accent)]" />
            <p className="flex-1">FM tuner found on the header.</p>
            <button
              type="button"
              onClick={() => setShowRadioSetup(true)}
              className="rounded-full bg-[var(--accent)] px-3 py-1.5 text-xs font-medium text-white"
            >
              Set it up
            </button>
            <button
              type="button"
              aria-label="Hide"
              onClick={() => {
                localStorage.setItem("safydo.radioSetupNotice", "hidden");
                setTunerNoticeHidden(true);
              }}
              className="text-mist hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        )}
        {showRadioSetup && (
          <Suspense fallback={null}>
            <radioSetup.Part open onClose={() => setShowRadioSetup(false)} />
          </Suspense>
        )}

        {/* Responsive layout: single column on phones, two-column (2fr / 1fr)
            from lg up. Each column is its own vertical stack, so cards never
            leave cross-row gaps regardless of height. */}
        <main className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div className="space-y-4 lg:col-span-2">
            <NowPlaying status={status} connected={connected} bandsRef={bandsRef} onChange={refresh} />

            <div className="grid gap-4 sm:grid-cols-2">
              <TransportControls
                mpv={player?.mpv}
                live={Boolean(status?.radio?.listening || status?.cast)}
                onAction={refresh}
                recording={player?.recording}
                canRecord={modules.recordings}
                canResume={Boolean(player?.saved?.source)}
                recordable={Boolean(status?.radio?.listening || player?.live)}
              />
              <VolumeSlider
                volume={Math.round(player?.mpv.volume ?? player?.volume_config ?? 80)}
                hwVolume={player?.hw_volume}
                followHardware={Boolean(player?.volume_follow_hardware)}
                speakerIgnoresVolume={Boolean(player?.speaker_ignores_volume)}
                speakerNoRemoteVolume={player?.speaker_remote_volume === false}
                volumeConfig={player?.volume_config}
                volumeSplit={Boolean(player?.volume_split)}
                fade={player?.volume_fade}
                muted={Boolean(player?.muted)}
                onChange={refresh}
              />
            </div>

            <SleepAlarm timers={status?.timers} onChange={refresh} />
            <RecordingNow schedules={status?.schedules} onChange={refresh} />

            {/* Only with a tuner that is switched on AND answering. Every other
                state (off, no board, tools missing, reboot needed, board silent)
                is explained under Settings -> Hardware instead. */}
            {panelOrder.map((id) => {
              switch (id) {
                case "radio":
                  // The Codec Zero's live inputs travel with FM: both are live
                  // sources off the header.
                  return (
                    <Fragment key={id}>
                      {(status?.radio?.state === "ready" || status?.radio?.state === "playing") && (
                        <RadioPanel onChange={refresh} />
                      )}
                      <CodecInputsPanel onChange={refresh} levelRef={inputLevelRef} />
                    </Fragment>
                  );
                case "stations":
                  return <StreamBrowser key={id} onPlay={refresh} />;
                case "links":
                  return modules.links ? (
                    <LinksPanel
                      key={id}
                      onPlay={refresh}
                      currentId={
                        status?.player.saved.source === "link" ? status.player.saved.meta?.link_id : undefined
                      }
                      playlistId={
                        status?.player.saved.source === "link_playlist"
                          ? status.player.saved.meta?.playlist_id
                          : undefined
                      }
                      playlistPos={status?.player.mpv.playlist_pos}
                    />
                  ) : null;
                case "files":
                  return modules.files ? (
                    <FilesBrowser
                      key={id}
                      onPlay={refresh}
                      saved={status?.player.saved}
                      playingPos={status?.player.mpv.playlist_pos}
                    />
                  ) : null;
                default:
                  return null;
              }
            })}
            {status?.songs && <SongsPanel status={status.songs} onChange={refresh} />}
            {modules.recordings && (
              <RecordingsPanel
                recording={player?.recording}
                version={status?.schedules?.running.length ?? 0}
                onPlay={refresh}
                playingPath={player?.saved.source === "recording" ? player.saved.path : undefined}
              />
            )}
          </div>

          <div className="space-y-4">
            <EqPanel
              presetId={player?.eq.id ?? "flat"}
              presetName={player?.eq.name}
              enabled={eqEnabled}
              eqApplied={player?.eq.eq_applied}
              bands={player?.eq.bands}
              bandFreqs={player?.eq.band_freqs}
              onChange={refresh}
            />
            <BluetoothPanel
              bt={status?.bluetooth ?? {}}
              primaryMac={status?.primary_mac}
              onRefresh={refresh}
            />
            <NetworkPanel />
          </div>
        </main>

        <footer className="mt-8 flex items-center justify-center gap-1">
          <button
            type="button"
            onClick={() => openSettings()}
            className="flex items-center gap-2 rounded-xl px-4 py-2 text-xs text-mist transition-colors hover:bg-white/5 hover:text-white"
          >
            <Settings className="h-3.5 w-3.5" />
            Settings · Diagnostics · Shut down
          </button>
          {/* Both open off-box, which on a player that usually lives on a LAN
              with no route out will simply not load — hence a new tab, so a
              dead link never takes the UI down with it. */}
          <a
            href="https://github.com/anducampu/SAFYDO"
            target="_blank"
            rel="noreferrer noopener"
            title="Source on GitHub"
            aria-label="Source on GitHub"
            className="rounded-xl p-2 text-mist transition-colors hover:bg-white/5 hover:text-white"
          >
            <Github className="h-3.5 w-3.5" />
          </a>
          <a
            href="https://andu.ro/safydo"
            target="_blank"
            rel="noreferrer noopener"
            title="Project website"
            aria-label="Project website"
            className="rounded-xl p-2 text-mist transition-colors hover:bg-white/5 hover:text-white"
          >
            <Globe className="h-3.5 w-3.5" />
          </a>
          <a
            href="https://buymeacoffee.com/anducampuf"
            target="_blank"
            rel="noreferrer noopener"
            title="Buy me a coffee"
            aria-label="Buy me a coffee"
            className="rounded-xl p-2 text-mist transition-colors hover:bg-white/5 hover:text-white"
          >
            <Coffee className="h-3.5 w-3.5" />
          </a>
        </footer>
      </div>

      {settingsUsed && (
        <Suspense fallback={null}>
          <settings.Part
            open={showSettings}
            onClose={() => setShowSettings(false)}
            startTab={settingsTab}
            timers={status?.timers}
            schedules={status?.schedules}
          />
        </Suspense>
      )}
    </div>
  );
}
