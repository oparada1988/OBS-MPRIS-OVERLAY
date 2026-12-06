(() => {
  const qs = new URLSearchParams(window.location.search);
  const previewMode = qs.get("preview") === "1" || qs.get("preview") === "true";
  const playerOverride = qs.get("player");

  const card = document.getElementById("card");
  const backdrop = document.getElementById("backdrop");
  const coverArt = document.getElementById("cover-art");
  const vinylArt = document.getElementById("vinyl-art");
  const playerNameEl = document.getElementById("player-name");
  const titleWrap = document.getElementById("title-wrap");
  const titleMarquee = document.getElementById("title-marquee");
  const titleEl = document.getElementById("track-title");
  const artistEl = document.getElementById("track-artist");
  const albumSep = document.getElementById("album-sep");
  const albumEl = document.getElementById("track-album");
  const progressFill = document.getElementById("progress-fill");
  const compactFill = document.getElementById("compact-progress-fill");
  const elapsedEl = document.getElementById("time-elapsed");
  const totalEl = document.getElementById("time-total");
  const previewBar = document.getElementById("preview-bar");
  const previewDims = document.getElementById("preview-dims");

  if (previewMode) {
    document.body.classList.add("is-preview");
    previewBar.hidden = false;
  }

  const STYLE_DIMS = {
    glass: "520 × 156",
    compact: "560 × 92",
    vinyl: "340 × 396",
  };

  let state = {
    track: null,
    config: null,
    receivedAt: performance.now(),
    lastTrackKey: "",
    lastArtHash: "",
    extractedRgb: null,
  };

  function hexToRgb(hex) {
    const clean = (hex || "#38bdf8").replace("#", "").trim();
    const full = clean.length === 3 ? clean.split("").map((c) => c + c).join("") : clean;
    const n = parseInt(full, 16);
    if (Number.isNaN(n)) return [56, 189, 248];
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function rgbToHex(r, g, b) {
    return (
      "#" +
      [r, g, b]
        .map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0"))
        .join("")
    );
  }

  function extractAccentFromImage(img) {
    try {
      const canvas = document.createElement("canvas");
      const size = 24;
      canvas.width = size;
      canvas.height = size;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(img, 0, 0, size, size);
      const pixels = ctx.getImageData(0, 0, size, size).data;

      let bestScore = -1;
      let bestRgb = null;
      let sumR = 0;
      let sumG = 0;
      let sumB = 0;
      let count = 0;

      for (let i = 0; i < pixels.length; i += 4) {
        const a = pixels[i + 3];
        if (a < 180) continue;
        const r = pixels[i];
        const g = pixels[i + 1];
        const b = pixels[i + 2];
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const lum = (max + min) / 510;
        const sat = max === 0 ? 0 : (max - min) / max;

        sumR += r;
        sumG += g;
        sumB += b;
        count++;

        // Prefer vivid, mid-bright colors that read cleanly on both dark and light cards
        const lumWeight = 1 - Math.abs(lum - 0.56) * 1.6;
        const score = sat * 2.2 + Math.max(0, lumWeight);
        if (score > bestScore && lum > 0.22 && lum < 0.85) {
          bestScore = score;
          bestRgb = [r, g, b];
        }
      }

      let rgb = bestRgb || (count > 0 ? [sumR / count, sumG / count, sumB / count] : null);
      if (!rgb) return null;

      // Lift overly dim accents slightly for crisp legibility
      const maxC = Math.max(rgb[0], rgb[1], rgb[2]);
      if (maxC < 145 && maxC > 1) {
        const boost = 165 / maxC;
        rgb = rgb.map((c) => Math.min(255, c * boost));
      }
      return rgb.map((v) => Math.round(v));
    } catch {
      return null;
    }
  }

  function applyAccent(cfg) {
    const mode = qs.get("accent_mode") || (cfg && cfg.accent_mode) || "album";
    const fallbackHex = qs.get("accent") || (cfg && cfg.accent_color) || "#38bdf8";
    let rgb = hexToRgb(fallbackHex);
    if (mode === "album" && state.extractedRgb) {
      rgb = state.extractedRgb;
    }
    const hex = rgbToHex(rgb[0], rgb[1], rgb[2]);
    document.documentElement.style.setProperty("--accent", hex);
    document.documentElement.style.setProperty("--accent-rgb", `${rgb[0]}, ${rgb[1]}, ${rgb[2]}`);
  }

  function applyConfig(rawCfg) {
    const cfg = Object.assign({}, rawCfg || {});
    if (qs.get("style")) cfg.style = qs.get("style");
    if (qs.get("surface")) cfg.theme_surface = qs.get("surface");
    if (qs.get("align")) cfg.align = qs.get("align");
    if (qs.get("autohide") !== null) cfg.autohide = qs.get("autohide") === "1" || qs.get("autohide") === "true";

    const style = ["glass", "compact", "vinyl"].includes(cfg.style) ? cfg.style : "glass";
    const surface = ["dark", "midnight", "light"].includes(cfg.theme_surface) ? cfg.theme_surface : "dark";
    const align = ["left", "center", "right"].includes(cfg.align) ? cfg.align : "left";

    document.body.classList.remove(
      "style-glass",
      "style-compact",
      "style-vinyl",
      "surface-dark",
      "surface-midnight",
      "surface-light",
      "align-left",
      "align-center",
      "align-right"
    );
    document.body.classList.add(`style-${style}`, `surface-${surface}`, `align-${align}`);

    const alpha = Math.max(0, Math.min(100, Number(cfg.bg_opacity ?? 78))) / 100;
    const radius = Math.max(0, Math.min(32, Number(cfg.corner_radius ?? 18)));
    const scale = Math.max(80, Math.min(140, Number(cfg.text_scale ?? 100))) / 100;

    document.documentElement.style.setProperty("--bg-alpha", alpha.toFixed(2));
    document.documentElement.style.setProperty("--radius", `${radius}px`);
    document.documentElement.style.setProperty("--scale", scale.toFixed(2));

    card.classList.toggle("no-art", cfg.show_art === false);
    card.classList.toggle("no-progress", cfg.show_progress === false);
    card.classList.toggle("no-badge", cfg.show_player_badge === false);

    if (previewMode) {
      previewDims.textContent = `Recommended OBS Size: ${STYLE_DIMS[style] || "520 × 156"}`;
    }

    applyAccent(cfg);
    return cfg;
  }

  function updateMarquee(enabled) {
    titleWrap.classList.remove("scrolling");
    titleWrap.style.removeProperty("--marquee-shift");
    titleWrap.style.removeProperty("--marquee-dur");
    if (!enabled) return;

    requestAnimationFrame(() => {
      const overflow = titleMarquee.scrollWidth - titleWrap.clientWidth;
      if (overflow > 8) {
        const shift = overflow + 18;
        const dur = Math.max(8, Math.min(26, shift / 24 + 5));
        titleWrap.style.setProperty("--marquee-shift", `${shift}px`);
        titleWrap.style.setProperty("--marquee-dur", `${dur.toFixed(1)}s`);
        titleWrap.classList.add("scrolling");
      }
    });
  }

  function formatMs(ms) {
    const totalSec = Math.max(0, Math.floor((ms || 0) / 1000));
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${mins}:${secs.toString().padStart(2, "0")}`;
  }

  function applyTrack(track, cfg) {
    const hasTrack = Boolean(track && (track.title || track.artist));
    const isPlaying = Boolean(track && track.status === "Playing");
    const shouldHide = !hasTrack || (cfg.autohide && !isPlaying);

    card.classList.toggle("is-playing", isPlaying);
    card.classList.toggle("is-hidden", shouldHide && !previewMode);

    if (!hasTrack) {
      playerNameEl.textContent = "Waiting for MPRIS";
      titleEl.textContent = "Nothing Playing";
      artistEl.textContent = "Start Spotify, Music Assistant, or any media player";
      albumEl.hidden = true;
      albumSep.hidden = true;
      coverArt.classList.remove("loaded");
      coverArt.removeAttribute("src");
      vinylArt.removeAttribute("src");
      backdrop.style.backgroundImage = "none";
      state.lastArtHash = "";
      state.extractedRgb = null;
      applyAccent(cfg);
      updateMarquee(false);
      return;
    }

    const trackKey = `${track.bus_name}|${track.track_id}|${track.title}|${track.artist}`;
    if (trackKey !== state.lastTrackKey) {
      state.lastTrackKey = trackKey;
      card.classList.remove("track-swap");
      void card.offsetWidth;
      card.classList.add("track-swap");
    }

    playerNameEl.textContent = track.identity || "Media";
    titleEl.textContent = track.title || "Unknown Title";
    artistEl.textContent = track.artist || track.identity || "";

    const showAlbum = Boolean(cfg.show_album && track.album && track.album !== track.title);
    albumEl.textContent = track.album || "";
    albumEl.hidden = !showAlbum;
    albumSep.hidden = !showAlbum || !artistEl.textContent;

    if (track.art_hash && track.art_endpoint) {
      if (track.art_hash !== state.lastArtHash) {
        state.lastArtHash = track.art_hash;
        const artUrl = track.art_endpoint;
        coverArt.onload = () => {
          coverArt.classList.add("loaded");
          backdrop.style.backgroundImage = `url("${artUrl}")`;
          state.extractedRgb = extractAccentFromImage(coverArt);
          applyAccent(state.config);
        };
        coverArt.onerror = () => {
          coverArt.classList.remove("loaded");
          backdrop.style.backgroundImage = "none";
          state.extractedRgb = null;
          applyAccent(state.config);
        };
        coverArt.src = artUrl;
        vinylArt.src = artUrl;
      }
    } else {
      state.lastArtHash = "";
      state.extractedRgb = null;
      coverArt.classList.remove("loaded");
      coverArt.removeAttribute("src");
      vinylArt.removeAttribute("src");
      backdrop.style.backgroundImage = "none";
      applyAccent(cfg);
    }

    updateMarquee(cfg.marquee !== false);
  }

  function handlePayload(payload) {
    if (!payload) return;
    state.receivedAt = performance.now();
    state.track = payload.track || null;
    state.config = applyConfig(payload.config || {});
    applyTrack(state.track, state.config);
  }

  function tickProgress() {
    const t = state.track;
    if (t && t.duration_ms > 0) {
      const elapsedSince = t.status === "Playing" ? performance.now() - state.receivedAt : 0;
      const pos = Math.min(t.duration_ms, Math.max(0, (t.position_ms || 0) + elapsedSince));
      const pct = Math.max(0, Math.min(100, (pos / t.duration_ms) * 100));
      progressFill.style.width = `${pct.toFixed(2)}%`;
      compactFill.style.width = `${pct.toFixed(2)}%`;
      elapsedEl.textContent = formatMs(pos);
      totalEl.textContent = formatMs(t.duration_ms);
    } else {
      progressFill.style.width = "0%";
      compactFill.style.width = "0%";
      elapsedEl.textContent = "0:00";
      totalEl.textContent = "0:00";
    }
    requestAnimationFrame(tickProgress);
  }

  function buildEndpoint(base) {
    return playerOverride ? `${base}?player=${encodeURIComponent(playerOverride)}` : base;
  }

  function connectSSE() {
    const es = new EventSource(buildEndpoint("/events"));
    es.onmessage = (ev) => {
      try {
        handlePayload(JSON.parse(ev.data));
      } catch {}
    };
    es.onerror = () => {
      es.close();
      setTimeout(connectSSE, 2000);
    };
  }

  // Initial fetch + live SSE stream
  fetch(buildEndpoint("/api/state"))
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (data) handlePayload(data);
    })
    .catch(() => {});

  connectSSE();
  requestAnimationFrame(tickProgress);
})();
