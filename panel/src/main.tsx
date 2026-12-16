import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { storageLock } from "./lib/storageLock";
import "./styles.css";

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App fetch={(input, init) => window.fetch(input, init)} locks={"locks" in navigator ? navigator.locks : storageLock(storage())} storage={storage()} languages={navigator.languages ?? [navigator.language]} />
    </StrictMode>,
  );
}
