<script lang="ts">
  import type { ScreenProps } from '..';

  // The house alarm in away mode (backend/providers/security.py, siren_on): the whole screen
  // flashing red, for its 10 minutes or until it's disarmed (then an "interrupt_end" takes it off).
  // Over the header and footer too (position: fixed), so it's seen from across a room or through a
  // window. Not closed by a tap: only disarming stops it.
  let { options }: ScreenProps = $props();
  const source = $derived(String(options?.source ?? 'Movement'));
</script>

<div class="alarm" role="alert">
  <div class="inner">
    <div class="word">ALARM</div>
    <div class="what">Movement: {source}</div>
    <div class="help">This house is protected. The owners have been alerted and you are being recorded.</div>
    <div class="how">To stop it: disarm on the phone, or with the tag at the front door</div>
  </div>
</div>

<style>
  /* No inset, gap or min()/max(): the TVs' Chromium 68 hasn't got them. */
  .alarm {
    position: fixed;
    top: 0;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 1000;
    display: flex;
    align-items: center;
    justify-content: center;
    text-align: center;
    color: #fff;
    background: #b00000;
    -webkit-animation: flash 1s steps(1) infinite;
    animation: flash 1s steps(1) infinite;
  }
  .inner {
    padding: 4vh 6vw;
  }
  .word {
    font-size: 22vh;
    font-weight: 800;
    letter-spacing: 0.08em;
    line-height: 1;
  }
  .what {
    margin-top: 4vh;
    font-size: 6vh;
    font-weight: 600;
  }
  .help {
    margin-top: 3vh;
    font-size: 3.6vh;
  }
  .how {
    margin-top: 2vh;
    font-size: 3vh;
    opacity: 0.85;
  }
  @-webkit-keyframes flash {
    0% { background: #d00000; color: #fff; }
    50% { background: #000; color: #ff3b30; }
  }
  @keyframes flash {
    0% { background: #d00000; color: #fff; }
    50% { background: #000; color: #ff3b30; }
  }
</style>
