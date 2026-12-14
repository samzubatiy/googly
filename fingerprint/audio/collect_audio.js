// Audio fingerprinting: how this machine processes sound through the Web Audio API
// (the same sound comes out very slightly different on different hardware / browsers)


// based on the audio fingerprint technique used by FingerprintJS
// (https://github.com/fingerprintjs/fingerprintjs)
async function audioSum() {
    // use the normal OfflineAudioContext, or the older safari name if the normal one doesn't exist
    const AudioCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;

    // make an offline audio context: 1 channel (mono), 5000 samples long, 44100 samples per second.
    // offline means it calculates the sound into memory instead of playing it, so it's silent and fast
    const context = new AudioCtx(1, 5000, 44100);

    // the sound source: a triangle shaped wave at 10000 Hz (a very high pitch)
    const oscillator = context.createOscillator();
    oscillator.type = "triangle";
    oscillator.frequency.value = 10000;

    // the effect: a compressor that turns down loud sound.
    // its math is complicated so different machines round things slightly differently
    const compressor = context.createDynamicsCompressor();
    compressor.threshold.value = -50; // start compressing above -50 dB
    compressor.knee.value = 40; // ease into compressing over a 40 dB range
    compressor.ratio.value = 12; // compress strongly
    compressor.attack.value = 0; // react instantly
    compressor.release.value = 0.25; // recover over a quarter of a second

    // plug everything together: oscillator -> compressor -> output
    oscillator.connect(compressor);
    compressor.connect(context.destination);

    // start the oscillator at time 0
    oscillator.start(0);

    // calculate all 5000 samples. this returns a promise so we wait for it with await
    const buffer = await context.startRendering();

    // get the list of samples from channel 0 (our only channel)
    const samples = buffer.getChannelData(0);

    // add up the absolute value of the last 500 samples.
    // absolute value because samples go negative and positive and would otherwise mostly cancel out
    let sum = 0;
    for (let i = 4500; i < 5000; i++) {
        sum += Math.abs(samples[i]);
    }

    // this number is the fingerprint, e.g. 124.04347527516074
    return sum;
}

async function audioSumWithSimpleFarbling() {
    // simple farbling: some privacy browsers multiply every sample by (1 + small random noise),
    // with fresh noise on every call to getChannelData. this version still gives the same number every time

    // how many times to repeat the measurement. more runs = less noise left over, but slower
    const runs = 100;

    // add up the result of many separate measurements
    let total = 0;
    for (let i = 0; i < runs; i++) {
        // each call renders the sound again and calls getChannelData again,
        // so each result has its own new random noise
        total += await audioSum();
    }

    // the average. the noise is just as likely to be up as down,
    // so it mostly cancels out and this ends up close to the real sum
    const average = total / runs;

    // a little noise is still left in the last digits, so round them off.
    // this way the same browser gives exactly the same number every time.
    // Math.round(x * 100) / 100 keeps 2 decimal places
    return Math.round(average * 100) / 100;
}

async function audioSumWithComplexFarbling() {
    // complex farbling (like Brave's): seeded noise on every sample, plus one random multiplier (+/- 5%) on the whole run.
    // this version compares the compressed sound to a plain reference in the same recording, so the multiplier cancels out

    // use the normal OfflineAudioContext, or the older safari name if the normal one doesn't exist
    const AudioCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    const sampleRate = 44100;

    // how many recordings to average. fewer than before because each recording is much longer
    const runs = 20;

    // makes one recording and returns (compressed part sum) / (plain part sum)
    async function measureOnce() {
        // 1 second of mono audio = 44100 samples
        const context = new AudioCtx(1, sampleRate, sampleRate);

        // first half of the recording: a plain triangle wave straight to the output.
        // this is our reference to compare against
        const plain = context.createOscillator();
        plain.type = "triangle";
        plain.frequency.value = 10000;
        plain.connect(context.destination);
        plain.start(0); // start at 0 seconds
        plain.stop(0.5); // stop at 0.5 seconds

        // second half of the recording: the same wave but through the compressor
        const wave = context.createOscillator();
        wave.type = "triangle";
        wave.frequency.value = 10000;

        const compressor = context.createDynamicsCompressor();
        compressor.threshold.value = -50;
        compressor.knee.value = 40;
        compressor.ratio.value = 12;
        compressor.attack.value = 0;
        compressor.release.value = 0.25;

        wave.connect(compressor);
        compressor.connect(context.destination);
        wave.start(0.5); // start at 0.5 seconds, right when the plain wave stops

        // calculate the audio and get the samples (this is where the farble gets applied)
        const buffer = await context.startRendering();
        const samples = buffer.getChannelData(0);

        // add up a lot of samples from the plain half.
        // skip the very start and end where the sound is turning on and off
        let plainSum = 0;
        for (let i = 1000; i < 21000; i++) {
            plainSum += Math.abs(samples[i]);
        }

        // add up a lot of samples from the compressed half.
        // the second half starts at sample 22050, and the compressor adds a small delay,
        // so start a bit later at 24000 to be safe
        let compressedSum = 0;
        for (let i = 24000; i < 44000; i++) {
            compressedSum += Math.abs(samples[i]);
        }

        // if the farble multiplied every sample by the same number, it cancels out here
        return compressedSum / plainSum;
    }

    // average many recordings to remove any noise that is new each time
    let total = 0;
    for (let i = 0; i < runs; i++) {
        total += await measureOnce();
    }
    const average = total / runs;

    // round off the last digits that still wobble. 4 decimal places
    return Math.round(average * 10000) / 10000;
}


// runs all 3 and returns their results (null for any that fail in this browser)
export async function collect() {
    const out = {};
    try { out["audio_sum"] = await audioSum(); } catch { out["audio_sum"] = null; }
    try { out["audio_sum_simple_farbled"] = await audioSumWithSimpleFarbling(); } catch { out["audio_sum_simple_farbled"] = null; }
    try { out["audio_sum_complex_farbled"] = await audioSumWithComplexFarbling(); } catch { out["audio_sum_complex_farbled"] = null; }
    return out;
}
