export interface ManifestEntry {
  file: string;
  integrity: string;
  released?: boolean;
}
export function nextManifest(
  previous: Record<string, ManifestEntry>,
  release: { current: string; released?: Record<string, string> },
  integrity: string,
  onDisk: (version: string) => string | null,
): Record<string, Required<ManifestEntry>>;
