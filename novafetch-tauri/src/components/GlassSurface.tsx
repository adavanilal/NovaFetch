import { useRef, type HTMLAttributes, type PointerEvent, type ReactNode } from "react";

interface GlassSurfaceProps extends HTMLAttributes<HTMLDivElement> {
  children: ReactNode;
  variant?: "panel" | "modal";
  interactive?: boolean;
  lift?: boolean;
}

/**
 * Reusable Liquid Glass container with zero-re-render pointer-tracked specular sheen.
 */
export function GlassSurface({
  children,
  className = "",
  variant = "panel",
  interactive = true,
  lift = false,
  onPointerMove,
  ...rest
}: GlassSurfaceProps) {
  const ref = useRef<HTMLDivElement>(null);

  const handleMove = (e: PointerEvent<HTMLDivElement>) => {
    if (interactive && ref.current) {
      const rect = ref.current.getBoundingClientRect();
      ref.current.style.setProperty("--gx", `${e.clientX - rect.left}px`);
      ref.current.style.setProperty("--gy", `${e.clientY - rect.top}px`);
    }
    onPointerMove?.(e);
  };

  const base = variant === "modal" ? "glass-modal" : "glass-panel";
  const sheen = interactive ? "glass-interactive" : "";
  const hoverLift = lift ? "glass-card-hover" : "";

  return (
    <div
      ref={ref}
      onPointerMove={handleMove}
      className={`${base} ${sheen} ${hoverLift} ${className}`}
      {...rest}
    >
      {children}
    </div>
  );
}
