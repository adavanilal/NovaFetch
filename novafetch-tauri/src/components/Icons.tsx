import {
  FileArchive,
  FileAudio,
  FileCode2,
  FileText,
  Film,
  Magnet,
  Package,
} from "lucide-react";

interface FileIconProps {
  category: string;
  isVideo?: boolean;
  size?: number;
}

const ICON_MAP: Record<string, typeof Film> = {
  Video: Film,
  Music: FileAudio,
  Compressed: FileArchive,
  Program: Package,
  Document: FileText,
  Torrent: Magnet,
  Other: FileCode2,
};

/**
 * Monochrome smoked-glass icon tile keeping the palette serene and cohesive.
 */
export function FileTypeBadge({ category, isVideo, size = 16 }: FileIconProps) {
  const key = category === "Torrent" ? "Torrent" : isVideo ? "Video" : category;
  const Icon = ICON_MAP[key] || FileCode2;

  return (
    <div
      className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border"
      style={{
        background: "var(--glass-subtle-bg)",
        borderColor: "var(--glass-border)",
        boxShadow: "inset 0 1px 0 rgba(255,255,255,0.14)",
        color: "var(--text)",
      }}
    >
      <Icon size={size} strokeWidth={1.6} />
    </div>
  );
}
