// Canvas fingerprinting: 3 different ways to tell browsers apart with an HTML5 canvas
// (drawing text, detecting installed fonts, and drawing shapes with no text)

import { hash, canon, FONTS } from "./helpers.js";

function textCanvasFingerprint() {
    // make a canvas in memory. it never gets added to the page so the user never sees it
    const canvas = document.createElement("canvas");
    canvas.width = 400;
    canvas.height = 110;

    // the 2d context is the object we actually draw with
    const ctx = canvas.getContext("2d");

    // the text we draw. the sentence uses every letter of the alphabet (from Mowery & Shacham's "Pixel Perfect" canvas fingerprinting paper),
    // and we add digits, symbols, accented letters, greek and an emoji
    // because those often come from different fonts on different systems
    const text = "How quickly daft jumping zebras vex. 0123456789 !@#$%& éñü Ω 😃";

    // "top" means the y value we give is where the top of the text goes
    ctx.textBaseline = "top";

    // 1. normal filled text in a common font
    ctx.font = "16px Arial";
    ctx.fillStyle = "#f60";
    ctx.fillText(text, 2, 2);

    // 2. a different font, see through color, and a half pixel position
    // the see through color and half pixel make the browser blend and smooth the edges,
    // and that smoothing is different between systems
    ctx.font = "18px 'Times New Roman'";
    ctx.fillStyle = "rgba(102, 204, 0, 0.7)";
    ctx.fillText(text, 4.5, 26.5);

    // 3. outlined text instead of filled text, uses a different drawing path
    ctx.font = "bold 20px sans-serif";
    ctx.strokeStyle = "#069";
    ctx.strokeText(text, 2, 52);

    // 4. a generic font family. the browser picks whatever "monospace" means on this system
    ctx.font = "14px monospace";
    ctx.fillStyle = "#000";
    ctx.fillText(text, 2, 84);

    // read every pixel back out as one long string (a base64 png)
    const pixels = canvas.toDataURL();

    // measureText tells us how wide the browser thinks the text is in each font.
    // this changes when fonts or font rendering differ, so it is extra signal
    const widths = [];
    const fonts = ["16px Arial", "18px 'Times New Roman'", "16px serif", "16px sans-serif", "16px monospace"];
    for (const f of fonts) {
        ctx.font = f;
        widths.push(ctx.measureText(text).width);
    }

    // combine the pixels and the widths into one string and hash it
    const fp = pixels + "|" + widths.join(",");
    return hash(fp);
}

function detectInstalledFonts() {
    // figure out which of the fonts in FONTS (helpers.js) are installed on this system

    // we only use the canvas to measure text, we never draw anything
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");

    // text we measure. "m" is wide and "l" and "i" are narrow, so font differences show up clearly.
    // a big size makes small differences between fonts bigger and easier to notice
    const testText = "mmmmmmmmmmlli WwQq 0123456789";
    const fontSize = "72px";

    // the 3 default fonts the browser falls back to when a font is missing, generic font family keywords from CSS
    // they mean “whatever this system uses for that style.” The browser maps each keyword to a real installed font
    const baseFonts = ["monospace", "serif", "sans-serif"];

    // measures the test text in the given font and returns its size as a string.
    // width is how wide the text is, ascent and descent are how far it goes above and below the baseline
    function measure(font) {
        ctx.font = fontSize + " " + font;
        const m = ctx.measureText(testText);
        return m.width + "," + m.actualBoundingBoxAscent + "," + m.actualBoundingBoxDescent;
    }

    // measure each default font once. these are what a missing font would look like
    const baseSizes = {};
    for (const base of baseFonts) {
        baseSizes[base] = measure(base);
    }

    const inferredFonts = [];

    // check every font in the list from helpers.js
    for (const font of FONTS) {
        let installed = false;

        // use three baselines so that baseline is also flagged as installed, otherwise it would fallback and count as uninstalled
        for (const base of baseFonts) {
            // ask for the font first, with a default font as backup.
            // quotes around the name are needed for names with spaces like 'Times New Roman'
            const result = measure("'" + font + "', " + base);

            // if the size is different from the default, the browser must have used the real font ... so it is installed
            if (result !== baseSizes[base]) {
                installed = true;
                break;
            }
        }

        if (installed) {
            inferredFonts.push(font);
        }
    }

    // the fonts we think are installed, in the same order as FONTS so the result is always the same
    return inferredFonts;
}

function graphicalCanvasFingerprint() {
    // a canvas fingerprint with no text at all, for browsers that block text-based canvas fingerprinting
    
    // hidden canvas again, never added to the page
    const canvas = document.createElement("canvas");
    canvas.width = 300;
    canvas.height = 150;
    const ctx = canvas.getContext("2d");

    // no text anywhere in this function

    // 1. a plain solid rectangle
    ctx.fillStyle = "#f60";
    ctx.fillRect(10, 10, 100, 50);

    // 2. a rectangle filled with a gradient that fades from red to see through green to blue.
    // the browser has to calculate every color in between, and the rounding differs between systems
    const gradient = ctx.createLinearGradient(0, 0, 300, 150);
    gradient.addColorStop(0, "red");
    gradient.addColorStop(0.5, "rgba(0, 255, 0, 0.5)");
    gradient.addColorStop(1, "blue");
    ctx.fillStyle = gradient;
    ctx.fillRect(60, 30, 200, 80);

    // 3. three overlapping circles using "multiply" blending.
    // where they overlap the browser has to mix the colors, which uses more math that can differ.
    // circle edges are curved so they also get antialiased
    ctx.globalCompositeOperation = "multiply";
    const colors = ["rgb(255, 0, 255)", "rgb(0, 255, 255)", "rgb(255, 255, 0)"];
    const centers = [[100, 75], [140, 75], [120, 105]];
    for (let i = 0; i < 3; i++) {
        ctx.fillStyle = colors[i];
        ctx.beginPath();
        ctx.arc(centers[i][0], centers[i][1], 35, 0, Math.PI * 2);
        ctx.closePath();
        ctx.fill();
    }
    // go back to normal drawing (new shapes just go on top)
    ctx.globalCompositeOperation = "source-over";

    // 4. a thick curved line with a blurry shadow under it.
    // tests curve drawing, line joins and the shadow blur algorithm
    ctx.shadowBlur = 10;
    ctx.shadowColor = "rgba(0, 0, 0, 0.6)";
    ctx.strokeStyle = "#069";
    ctx.lineWidth = 4;
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(20, 140);
    ctx.bezierCurveTo(80, 0, 200, 200, 290, 20);
    ctx.stroke();
    // turn the shadow off so it doesn't affect the next drawings
    ctx.shadowBlur = 0;
    ctx.shadowColor = "rgba(0, 0, 0, 0)";

    // 5. thin see through lines that are rotated and placed between pixels.
    // these can't line up with the pixel grid so the browser has to antialias them
    ctx.save(); // remember the current settings
    ctx.translate(250, 110); // move the starting point
    ctx.rotate(0.3); // rotate everything drawn after this
    ctx.strokeStyle = "rgba(200, 0, 100, 0.8)";
    ctx.lineWidth = 0.7;
    for (let i = 0; i < 6; i++) {
        ctx.beginPath();
        ctx.moveTo(-30, -20 + i * 7.3);
        ctx.lineTo(30, -15 + i * 7.3);
        ctx.stroke();
    }
    ctx.restore(); // undo the move and rotate

    // 6. copy a small corner of the canvas and stretch it 3x bigger.
    // tests the image scaling filter, which also differs between browsers
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(canvas, 0, 0, 30, 30, 200, 0, 90, 90);

    // read all the pixels out as a string and hash it
    const fp = canvas.toDataURL();
    return hash(fp);
}

// runs all 3 and returns their results. each one is wrapped in try/catch so one failing can't break the others
export async function collect() {
    const out = {};
    try { out["text"]    = textCanvasFingerprint();      } catch { out["text"]    = null; }
    try { out["fonts"]   = detectInstalledFonts();       } catch { out["fonts"]   = null; }
    try { out["graphic"] = graphicalCanvasFingerprint(); } catch { out["graphic"] = null; }
    return out;
}
