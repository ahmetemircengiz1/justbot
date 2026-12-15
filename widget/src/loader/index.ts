// widget.js entry: runs once, from the <script> tag that loaded it (data-widget, data-key).
import { boot } from "./loader";

void boot(window, document.currentScript, (url, init) => window.fetch(url, init));
