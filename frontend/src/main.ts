import { mount } from 'svelte';
import App from './App.svelte';
// Fonts are bundled (not loaded from Google) so the screen works without internet at boot.
// Fixed weights rather than the variable font: old TV browsers render variable fonts badly.
import '@fontsource/inter/300.css';
import '@fontsource/inter/400.css';
import '@fontsource/inter/500.css';
import '@fontsource/inter/600.css';
import '@fontsource/inter/700.css';
import '@fontsource/amiri/arabic-400.css';
import './styles/theme.css';

export default mount(App, { target: document.getElementById('app')! });
