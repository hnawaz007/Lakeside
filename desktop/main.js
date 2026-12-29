// Lakeside desktop shell: starts the bundled Python server on a free local port, shows it in a window, and stops it on quit.
const { app, BrowserWindow, Menu, shell, dialog, ipcMain } = require('electron');
const { spawn } = require('child_process');
const net = require('net');
const http = require('http');
const path = require('path');
// The window and taskbar icon. Packaged, the files sit in resources/ (build/ is not inside the app archive, which is why Electron's own icon showed).
const appIcon = () => path.join(app.isPackaged ? process.resourcesPath : path.join(__dirname, 'build'), process.platform === 'win32' ? 'icon.ico' : 'icon.png');
const fs = require('fs');

let server = null, win = null, port = 0;
const EXE = process.platform === 'win32' ? 'lakeside-server.exe' : 'lakeside-server';

function freePort() {
  return new Promise((res, rej) => {
    const s = net.createServer();
    s.once('error', rej);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); });
  });
}

function serverPath() {
  // packaged: resources/server/lakeside-server.exe; from source (npm start): the PyInstaller output folder
  const packaged = path.join(process.resourcesPath || '', 'server', EXE);
  if (app.isPackaged) return { cmd: packaged, args: [], cwd: path.dirname(packaged) };
  const built = path.join(__dirname, 'backend-dist', 'lakeside-server', EXE);
  if (fs.existsSync(built)) return { cmd: built, args: [], cwd: path.dirname(built) };
  return { cmd: process.platform === 'win32' ? 'python' : 'python3', args: [path.join(__dirname, '..', 'app.py')], cwd: path.join(__dirname, '..') };
}

function waitReady(p, tries = 120) {
  return new Promise((res, rej) => {
    const go = n => {
      const r = http.get({ host: '127.0.0.1', port: p, path: '/', timeout: 1000 }, x => { x.resume(); res(); });
      r.on('error', () => n <= 0 ? rej(new Error('The Lakeside server did not start.')) : setTimeout(() => go(n - 1), 500));
      r.on('timeout', () => r.destroy());
    };
    go(tries);
  });
}

// native file dialog (replaces the Python/tkinter one, which is not reliable in the Linux package)
ipcMain.handle('pick-file', async () => {
  const r = await dialog.showOpenDialog(win, { title: 'Open a data file (it is used where it is, not copied)', properties: ['openFile'],
    filters: [{ name: 'Data files', extensions: ['csv','tsv','txt','psv','parquet','pq','json','ndjson','jsonl','xlsx','xls'] }, { name: 'All files', extensions: ['*'] }] });
  return r.canceled || !r.filePaths.length ? '' : r.filePaths[0];
});

async function start() {
  port = await freePort();
  const data = path.join(app.getPath('userData'), 'workspace');   // %APPDATA%\Lakeside\workspace: models, chats, dashboards, settings
  const s = serverPath();
  server = spawn(s.cmd, s.args, {
    cwd: s.cwd, windowsHide: true,
    env: { ...process.env, LAKESIDE_PORT: String(port), LAKESIDE_DATA: data, LAKESIDE_VERSION: app.getVersion(), PYTHONIOENCODING: 'utf-8' },
  });
  let log = '';
  server.stdout.on('data', d => { log += d; });
  server.stderr.on('data', d => { log += d; });
  server.on('exit', code => { if (!app.isQuitting) { dialog.showErrorBox('Lakeside stopped', `The Lakeside server exited (code ${code}).\n\n${log.slice(-1500)}`); app.quit(); } });
  await waitReady(port);

  win = new BrowserWindow({
    width: 1500, height: 940, minWidth: 900, minHeight: 600, show: false, backgroundColor: '#12152b',
    icon: appIcon(), title: 'Lakeside',
    webPreferences: { contextIsolation: true, nodeIntegration: false, preload: path.join(__dirname, 'preload.js') },
  });
  Menu.setApplicationMenu(null);
  win.once('ready-to-show', () => win.show());
  // links to other sites open in the normal browser, never inside the app
  win.webContents.setWindowOpenHandler(({ url }) => { if (!url.startsWith(`http://127.0.0.1:${port}`)) shell.openExternal(url); return { action: url.startsWith(`http://127.0.0.1:${port}`) ? 'allow' : 'deny' }; });
  win.webContents.on('will-navigate', (e, url) => { if (!url.startsWith(`http://127.0.0.1:${port}`)) { e.preventDefault(); shell.openExternal(url); } });
  win.webContents.on('before-input-event', (e, i) => { if (i.type === 'keyDown' && (i.key === 'F12' || (i.control && i.shift && i.key.toLowerCase() === 'i'))) win.webContents.toggleDevTools(); });
  await win.loadURL(`http://127.0.0.1:${port}/`);
}

function stopServer() {
  app.isQuitting = true;
  if (server && !server.killed) {
    if (process.platform === 'win32') { try { spawn('taskkill', ['/pid', String(server.pid), '/T', '/F'], { windowsHide: true }); } catch { server.kill(); } }
    else server.kill('SIGTERM');
  }
}

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
  app.whenReady().then(() => start().catch(e => { dialog.showErrorBox('Lakeside could not start', String(e.message || e)); stopServer(); app.quit(); }));
  app.on('window-all-closed', () => app.quit());   // also on macOS: closing the window ends the app and its server
  app.on('before-quit', stopServer);
}
