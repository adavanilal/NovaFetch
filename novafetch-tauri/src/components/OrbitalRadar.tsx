import { ArrowDown } from "lucide-react";
import type { SegmentInfo } from "../types";

interface OrbitalRadarProps {
  active: boolean;
  segments: SegmentInfo[];
  peers?: number;
  label?: string;
  size?: number;
}

/**
 * Minimal concentric smoked-glass orbital visualizer inspired by tactile radial telemetry.
 * Shows live HTTP segments or BitTorrent peers orbiting the transfer core.
 */
export function OrbitalRadar({
  active,
  segments,
  peers,
  label,
  size = 188,
}: OrbitalRadarProps) {
  const nodes: { key: string; angle: number; radiusPct: number; state: string; tag: string }[] = [];

  if (segments.length > 0) {
    const shown = segments.slice(0, 8);
    shown.forEach((s, i) => {
      const angle = (i / Math.max(1, shown.length)) * 360 - 45;
      const radiusPct = i % 2 === 0 ? 40 : 28;
      nodes.push({
        key: `seg-${s.index}`,
        angle,
        radiusPct,
        state: s.status,
        tag: `S${s.index + 1}`,
      });
    });
  } else if (typeof peers === "number" && peers > 0) {
    const cnt = Math.min(peers, 6);
    for (let i = 0; i < cnt; i++) {
      nodes.push({
        key: `p-${i}`,
        angle: (i / cnt) * 360 - 30,
        radiusPct: i % 2 === 0 ? 39 : 27,
        state: "downloading",
        tag: `P${i + 1}`,
      });
    }
  } else {
    [
      { angle: -38, radiusPct: 39, tag: "HTTP" },
      { angle: 120, radiusPct: 39, tag: "HLS" },
      { angle: 225, radiusPct: 28, tag: "P2P" },
    ].forEach((n, i) => {
      nodes.push({
        key: `idle-${i}`,
        angle: n.angle,
        radiusPct: n.radiusPct,
        state: active ? "downloading" : "idle",
        tag: n.tag,
      });
    });
  }

  return (
    <div
      className="relative mx-auto flex items-center justify-center"
      style={{ width: size, height: size }}
    >
      {/* Concentric hairline glass rings */}
      {[100, 74, 48].map((pct) => (
        <div
          key={pct}
          className="absolute rounded-full border"
          style={{
            width: `${pct}%`,
            height: `${pct}%`,
            borderColor: "var(--glass-border)",
          }}
        />
      ))}

      {/* Soft pulse ring when transferring */}
      {active && (
        <div
          className="radar-ping absolute rounded-full border"
          style={{
            width: "50%",
            height: "50%",
            borderColor: "var(--glass-border-bright)",
          }}
        />
      )}

      {/* Subtle orbiting glass nodes */}
      <div
        className={`absolute inset-0 ${active ? "radar-orbit-slow" : ""}`}
        style={{ pointerEvents: "none" }}
      >
        {nodes.map((node) => {
          const rad = (node.angle * Math.PI) / 180;
          const x = 50 + Math.cos(rad) * node.radiusPct;
          const y = 50 + Math.sin(rad) * node.radiusPct;
          const isDone = node.state === "completed";
          const isAct = node.state === "downloading";
          return (
            <div
              key={node.key}
              className="absolute -translate-x-1/2 -translate-y-1/2 rounded-full border px-2 py-0.5 text-[9.5px] font-medium tabular backdrop-blur-md"
              style={{
                left: `${x}%`,
                top: `${y}%`,
                background: isDone
                  ? "rgba(110, 231, 183, 0.14)"
                  : "var(--glass-strong-bg)",
                borderColor: isDone
                  ? "rgba(110, 231, 183, 0.35)"
                  : isAct
                    ? "var(--glass-border-bright)"
                    : "var(--glass-border)",
                color: isDone
                  ? "var(--ok)"
                  : isAct
                    ? "var(--text)"
                    : "var(--text-muted)",
              }}
            >
              {node.tag}
            </div>
          );
        })}
      </div>

      {/* Center frosted core */}
      <div
        className="relative z-10 flex h-12 w-12 items-center justify-center rounded-full border backdrop-blur-xl"
        style={{
          background: "var(--glass-bg)",
          borderColor: "var(--glass-border-bright)",
          boxShadow: "var(--glass-rim), 0 0 28px rgba(255,255,255,0.08)",
          color: active ? "var(--text)" : "var(--text-secondary)",
        }}
      >
        <ArrowDown size={17} strokeWidth={1.6} />
      </div>

      {label && (
        <span
          className="absolute -bottom-1 rounded-full border px-2.5 py-0.5 text-[10px] tabular backdrop-blur-md"
          style={{
            background: "var(--glass-strong-bg)",
            borderColor: "var(--glass-border)",
            color: "var(--text-muted)",
          }}
        >
          {label}
        </span>
      )}
    </div>
  );
}
