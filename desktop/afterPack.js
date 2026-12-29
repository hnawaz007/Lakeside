// Put Lakeside's icon into the Windows exe (Explorer, Start menu, shortcuts, taskbar).
// electron-builder would do this itself, but its helper needs symlink rights Windows does not give by default (signAndEditExecutable is off), so rcedit runs directly.
const path = require('path');
module.exports = async ctx => {
  if (ctx.electronPlatformName !== 'win32') return;
  const rcedit = require('rcedit');
  const exe = path.join(ctx.appOutDir, `${ctx.packager.appInfo.productFilename}.exe`);
  await rcedit(exe, { icon: path.join(__dirname, 'build', 'icon.ico') });
  console.log('  • icon set on', exe);
};
