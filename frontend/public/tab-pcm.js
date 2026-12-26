class TabPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Int16Array(512);
    this.n = 0;
  }
  process(inputs) {
    for (const v of inputs[0][0] || []) {
      this.samples[this.n++] = Math.round(Math.max(-1, Math.min(1, v)) * 32767);
      if (this.n === 512) {
        this.port.postMessage(this.samples, [this.samples.buffer]);
        this.samples = new Int16Array(512);
        this.n = 0;
      }
    }
    return true;
  }
}
registerProcessor("tab-pcm", TabPCM);
