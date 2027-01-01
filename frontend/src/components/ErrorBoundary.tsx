import { Component, type ReactNode } from "react";

/** A crash while drawing leaves a message, not a black page. It happens when
 * the page and the backend are of different versions, in the middle of an
 * update, so it tries again by itself. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  timer: number | undefined;

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch() {
    this.timer = window.setTimeout(() => window.location.reload(), 15000);
  }

  componentWillUnmount() {
    window.clearTimeout(this.timer);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="mx-auto max-w-md p-8 text-center text-sm">
        <p className="mb-2 font-medium">The page could not be shown.</p>
        <p className="mb-4 text-mist">
          The box may be installing an update. This page tries again every 15 seconds; the music is not affected.
        </p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="rounded-lg bg-white/10 px-3 py-1.5 transition-colors hover:bg-white/20"
        >
          Try now
        </button>
        <p className="mt-4 break-words text-xs text-mist">{this.state.error.message}</p>
      </div>
    );
  }
}
