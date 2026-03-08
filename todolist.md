目标：把当前目录 RMFS02 作为全新的独立 GitHub 仓库上传到 GitHub 的 RMFS02，绝对不要碰 RMFS01。

先检查：
pwd
Get-ChildItem -Force
git status
git remote -v
Test-Path .git

如果有旧 .git，就删掉并确认删除成功。
复用现有 .gitignore，没有就创建基础版。
然后 git init -b main。
不要直接 git add .，先列出将被纳入版本控制的文件，并帮我排除 .venv、__pycache__、backup_with_timestamp、日志、csv/json 导出、临时文件、大文件。
等我确认后再 add 和 commit。
GitHub 空仓库 RMFS02 创建好后，再添加 origin 到 RMFS02，并先执行 git remote -v 给我确认。
只有我确认 remote 正确指向 RMFS02 后，才允许 git push -u origin main。
