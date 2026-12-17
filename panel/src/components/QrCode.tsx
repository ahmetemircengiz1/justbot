import { useMemo } from "react";
import { qrModules, qrPath } from "../lib/embed";

/** A QR code drawn as SVG by React: no markup from a string, no image fetched. */
export function QrCode({ text, label }: { text: string; label: string }) {
  const { path, size } = useMemo(() => {
    const modules = qrModules(text);
    return { path: qrPath(modules), size: modules.length + 8 };
  }, [text]);
  return (
    <svg className="jb-qr" role="img" aria-label={label} viewBox={`0 0 ${size} ${size}`} width={size * 4} height={size * 4} shapeRendering="crispEdges">
      <rect width={size} height={size} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}
