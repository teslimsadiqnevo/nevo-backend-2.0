// Packs the scenario viewer build into one self-contained page for a
// claude.ai Artifact: CSS and JS inlined (the Artifact's CSP admits no
// other host's scripts), no <html>/<head>/<body> of its own (the host
// wraps the page), the Google Fonts link kept (the one stylesheet host
// allowed). Output: dist-viewer/viewer.html.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const dir = "dist-viewer";
const html = readFileSync(join(dir, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script[^>]*src="\.\/([^"]+)"[^>]*><\/script>/g)].map((m) => m[1]);
const styles = [...html.matchAll(/<link[^>]*rel="stylesheet"[^>]*href="\.\/([^"]+)"[^>]*>/g)].map((m) => m[1]);
if (scripts.length !== 1) throw new Error(`expected one entry script, found ${scripts.length}`);
if (/<link[^>]*rel="modulepreload"/.test(html)) throw new Error("build split into chunks; inline them too");

const read = (file) => readFileSync(join(dir, file), "utf8");
// A literal </script> inside the bundle would end the inline tag early.
const js = read(scripts[0]).replaceAll("</script", "<\\/script");
const css = styles.map(read).join("\n");

const page = `<title>Nevo Me Scenarios</title>
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet" />
<style>
${css}
</style>
<div id="root"></div>
<script type="module">
${js}
</script>
`;
writeFileSync(join(dir, "viewer.html"), page);
console.log(`viewer.html ${(page.length / 1024).toFixed(0)} KB`);
