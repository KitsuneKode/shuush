const { app, BrowserWindow } = require('electron');
app.whenReady().then(() => {
  const w = new BrowserWindow({ width: 900, height: 600, title: 'READY' });
  w.loadFile(process.env.PROBE_PAGE);
});
