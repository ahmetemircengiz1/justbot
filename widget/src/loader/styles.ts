// The launcher's style, adopted into its shadow root (no <style> parsing on the host page where
// constructable sheets exist, so a strict host CSP without 'unsafe-inline' still applies it).
export const LOADER_CSS = `
:host {
  all: initial;
}
.jb-launcher {
  position: fixed;
  bottom: max(20px, env(safe-area-inset-bottom));
  z-index: 2147483000;
  width: 56px;
  height: 56px;
  border: 0;
  border-radius: 50%;
  padding: 0;
  margin: 0;
  background: var(--jb-primary, #1f4e79);
  color: var(--jb-on-primary, #ffffff);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.28);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.jb-right {
  right: max(20px, env(safe-area-inset-right));
}
.jb-left {
  left: max(20px, env(safe-area-inset-left));
}
.jb-launcher:focus-visible {
  outline: 3px solid var(--jb-primary, #1f4e79);
  outline-offset: 3px;
  box-shadow: 0 0 0 3px #ffffff;
}
.jb-launcher svg {
  width: 28px;
  height: 28px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.jb-frame {
  position: fixed;
  bottom: calc(max(20px, env(safe-area-inset-bottom)) + 68px);
  z-index: 2147483000;
  width: 400px;
  max-width: calc(100vw - 40px);
  height: 640px;
  max-height: calc(100vh - 120px);
  border: 0;
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 8px 30px rgba(0, 0, 0, 0.3);
  color-scheme: normal;
}
.jb-frame[hidden] {
  display: none;
}
/* Phones: the frame takes the screen above the button and never covers it, so the button's own
   close stays reachable even when the page could not link up and show its close button. */
@media (max-width: 480px) {
  .jb-frame {
    top: 0;
    right: 0;
    left: 0;
    bottom: calc(max(20px, env(safe-area-inset-bottom)) + 68px);
    width: 100%;
    max-width: none;
    /* An iframe is a replaced element: top + bottom alone leave it at its 150px default height. */
    height: calc(100% - max(20px, env(safe-area-inset-bottom)) - 68px);
    max-height: none;
    border-radius: 0;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .jb-launcher {
    transition: transform 0.15s ease;
  }
  .jb-launcher:hover {
    transform: scale(1.05);
  }
}
`;
