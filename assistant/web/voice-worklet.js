'use strict';
// Runs on the audio thread during voice chat: turns the mic (usually 48 kHz on iPhone) into
// 16 kHz mono signed 16-bit PCM and posts ~100 ms chunks plus a loudness level for the orb.
// Downsampling averages the input samples behind each output sample (a simple low-pass),
// which is plenty for speech recognition.
const OUT_RATE = 16000;
const CHUNK = 1600; // 100 ms

class CerysCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / OUT_RATE; // input samples per output sample
    this.pos = 0;
    this.acc = 0;
    this.accN = 0;
    this.out = new Int16Array(CHUNK);
    this.n = 0;
    this.sumSq = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i];
      this.accN++;
      this.pos += 1;
      if (this.pos < this.step) continue;
      this.pos -= this.step;
      let v = this.acc / this.accN;
      this.acc = 0;
      this.accN = 0;
      v = v > 1 ? 1 : v < -1 ? -1 : v;
      this.out[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      this.sumSq += v * v;
      if (this.n === CHUNK) {
        const level = Math.sqrt(this.sumSq / CHUNK);
        this.port.postMessage({ pcm: this.out.buffer, level }, [this.out.buffer]);
        this.out = new Int16Array(CHUNK);
        this.n = 0;
        this.sumSq = 0;
      }
    }
    return true;
  }
}

registerProcessor('cerys-capture', CerysCapture);
