-- 占位模块：真实的歌单库由 tools/sync_radio.py 在每次保存歌曲池后生成到
-- <runner>\scripts\lib\netease_playlist.luau（安装时不会用本占位文件覆盖已生成的库）。
-- 游戏内按 START（手柄）/ F7（键盘）打开歌单页；同步 / 删歌后要重启游戏才刷新。
return { count = 0, songs = {} }
