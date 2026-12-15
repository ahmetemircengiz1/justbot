// The widget.js manifest (backend/app/static/loader/manifest.json) from the previous one, the
// release file (loader-release.json) and the version just built. Pure, so vitest checks it.
//
// Every entry's `released` is worked out again on each build: true exactly when
// loader-release.json pins that version to the integrity the entry (and its file) has. A pinned
// version that would change, has no entry, or whose file on disk no longer matches, fails the
// build: every snippet carries the pinned value for good.

const VERSION = /^v[1-9][0-9]{0,2}$/;

/**
 * @param {Record<string, {file: string, integrity: string, released?: boolean}>} previous
 * @param {{current: string, released?: Record<string, string>}} release
 * @param {string} integrity the sha384 of the version just built (release.current)
 * @param {(version: string) => string | null} onDisk the sha384 of a version's file as it is now
 */
export function nextManifest(previous, release, integrity, onDisk) {
  if (!VERSION.test(release.current)) throw new Error("loader-release.json: current must look like v1");
  const pins = release.released ?? {};
  const manifest = {};
  for (const [version, entry] of Object.entries(previous)) {
    if (!VERSION.test(version)) throw new Error(`manifest: bad version ${version}`);
    manifest[version] = { file: entry.file, integrity: entry.integrity };
  }
  manifest[release.current] = { file: `${release.current}/widget.js`, integrity };
  for (const [version, pin] of Object.entries(pins)) {
    if (!VERSION.test(version)) throw new Error(`loader-release.json: bad version ${version}`);
    if (!manifest[version]) throw new Error(`widget.js ${version} is released but no longer built or served`);
  }
  for (const [version, entry] of Object.entries(manifest)) {
    const pin = pins[version];
    if (pin && pin !== entry.integrity) {
      throw new Error(`widget.js ${version} is released (${pin}) and this build differs: ship it as a new version`);
    }
    if (version !== release.current && onDisk(version) !== entry.integrity) {
      throw new Error(`widget.js ${version} on disk does not match the manifest`);
    }
    entry.released = pin === entry.integrity;
  }
  return Object.fromEntries(Object.entries(manifest).sort(([a], [b]) => Number(a.slice(1)) - Number(b.slice(1))));
}
