# 凭据形态从要显示的任何字符串里抹掉。install.sh 与 tools/doctor.sh 共用这一份；只随仓库提供，
# 不进安装副本；必须保持 bash 3.2 兼容，sed 只用 POSIX ERE（GNU 与 BSD 都要对）。
#
# 覆盖的形态：
# - 令牌前缀：sk-… / sk_live_… / ghp_… 等 GitHub 前缀 / github_pat_… / xoxb-… / glpat-… /
#   npm_… / AKIA… / AIza…（Google）/ hf_…（HuggingFace）（都要求左边界）；
# - 变量：名字以 KEY / TOKEN / PASSWORD / PASSWD / PASS / SECRET / PWD 结尾（可再跟数字或 _数字）；
#   PAT / AUTH / BEARER 只认整名或前面是 _ / -（等号两边可以有空格）；shell 的工作目录变量
#   PWD / OLDPWD（整名）的值是路径不是密钥，原样保留；
# - 参数：--token / --api-key / --client-secret / --apikey 这类，=值 与空格分隔两种形式；
#   curl 的 -u / --user 只抹 user:pass 里冒号后的密码（没有冒号就不动）；带引号时按开头那个
#   引号配对抹到同一种引号为止，用户名部分不认 $ / {（免得把 bash -u "${X:-…}/x" 的路径抹掉）；
# - JSON / Python 片段里键名含 key / token / secret / password / pass / pwd / auth 的值：键与值
#   各自的引号可以是单引号或双引号（可混用；键名的引号可带 \" 转义），裸数字值同样抹掉；
# - YAML / 配置键值：键名含同一组关键词、冒号后空白，值是裸词或单 / 双引号串，只抹值；
# - URL 里的 user:pass@ 与 query 参数值 / 请求头 x-api-key / api-key / X-Auth-Token /
#   Authorization（scheme 可有可无）/ Basic … / Bearer …；Telegram 的 bot<数字>:<令牌>。
#
# 值的边界：到空白、; " ' & 为止（& 在 shell 里结束这个词、在 URL 里是下一个参数，要留下结构）；
# # 在词中间是字面字符，不截断。值可以是双引号段（可含 \" 转义）/ 单引号段 / $(…) / 反引号 /
# 转义字符的任意拼接，可以跨行；引号没闭合就抹到输入末尾——宁可多抹，不能把半截凭据留在屏幕上。
# 路径与其余结构原样保留（否则用户没法照着修）。
#
# 两段 sed：第一段把整个输入当一行处理（换行暂存为 ^A），只负责「值」可能带引号 / 转义 / 跨行的
# 规则（变量、--flag、JSON、Python 字典）；第二段逐行处理令牌前缀、请求头、YAML 键值与 curl -u，
# 保持它们原来的逐行语义。
#
# 名单的取舍见 docs/DECISIONS.md「凭据过滤在显示层」。
scrub() {
  local nl=$'\001' dq sq cs jv jvq evc v1 v2 k kw yscheme exprs exprs2 pwdeq
  dq='"([^"\\]|\\.)*("|$)'
  sq="'[^']*('|\$)"
  cs='\$\([^)]*\)|`[^`]*`'
  # 引号前允许一个反斜杠：命令在 shell 双引号里时 JSON 写成 \"key\": \"value\"，不认转义就会漏抹
  jv='"([^"\\]|\\.)*"'
  jvq='\\?"'                       # 一个引号，前面可带一个反斜杠（shell 双引号里的 \"）
  evc='([^"\\]|\\[^"])*'           # 转义 JSON 的值内容：不吞掉作为结束符的 \"（否则会吃掉后面的结构）
  v1="(${dq}|${sq}|${cs}|[^ ${nl};\"&'\\\\]|\\\\.)+"    # 变量：& 也结束这个词
  v2="(${dq}|${sq}|${cs}|[^ ${nl};\"'\\\\]|\\\\.)+"      # --flag：与旧规则一致，& 不终止
  exprs=()

  # shell 的工作目录变量 PWD / OLDPWD（整名）的值是路径不是密钥：先把等号换成占位符，让下面
  # 以 PWD 结尾的变量规则认不出，第一段跑完再还原。前面不是 _ / 字母数字才算整名，
  # 所以 MYSQL_PWD= / DB_PWD= 照常抹（\002 正常配置里不会出现）。
  pwdeq=$'\002'
  exprs=(-e "s/(^|[[:space:];|&(])(OLDPWD|PWD)([[:space:]]*)=/\\1\\2\\3${pwdeq}/g")

  # 变量名：等号两边可以有空格（aws_secret_access_key = abc）
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' \
           '[Pp][Aa][Ss][Ss][Ww][Dd]' '[Pp][Aa][Ss][Ss]' '[Ss][Ee][Cc][Rr][Ee][Tt]' \
           '[Pp][Ww][Dd]'; do
    # 名字以关键词结尾，可再跟数字或 _数字（OPENAI_KEY2= / API_TOKEN_1=）
    exprs+=(-e "s/(${k}(_?[0-9]+)?[[:space:]]*=)[[:space:]]*${v1}/\\1***/g")
  done
  for k in '[Pp][Aa][Tt]' '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    exprs+=(-e "s/((^|[^A-Za-z0-9])${k}[[:space:]]*=)[[:space:]]*${v1}/\\1***/g")   # 整名，或前面是 _ / - 等非字母数字
  done
  # --flag：=值 与空格分隔两种形式
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' \
           '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]' \
           '[Pp][Aa][Ss][Ss]' '[Pp][Ww][Dd]' \
           '[Ss][Ee][Cc][Rr][Ee][Tt]' '[Pp][Aa][Tt]' \
           '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]+)${v2}/\\1***/g")
  done
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]+)${v2}/\\1***/g")

  # JSON / Python / YAML 共用的键名关键词：多认一个 auth（Authorization / x-auth-token 等）
  kw=('[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Ss][Ee][Cc][Rr][Ee][Tt]' \
      '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]' \
      '[Pp][Aa][Ss][Ss]' '[Pp][Ww][Dd]' '[Aa][Uu][Tt][Hh]')

  # JSON / Python 片段：键名含关键词（大小写不敏感）时只抹值，键名与冒号保留。键与值各自的
  # 引号可以是单引号或双引号（{"api_key": 'abc'} / {'api_key': "abc"} 都算，混用也不漏），
  # 裸数字值（{"token": 123456789012345}）同样抹掉。普通写法与原规则一致；shell 双引号里的
  # \" 转义写法另用一条规则，值的内容不吞掉结束的 \"。
  for k in "${kw[@]}"; do
    exprs+=(-e "s/([\"'][A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[\"'][[:space:]]*:[[:space:]]*)${jv}/\\1\"***\"/g")
    exprs+=(-e "s/([\"'][A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[\"'][[:space:]]*:[[:space:]]*)'[^']*'/\\1'***'/g")
    exprs+=(-e "s/([\"'][A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[\"'][[:space:]]*:[[:space:]]*)[0-9]+/\\1***/g")
    exprs+=(-e "s/((${jvq})[A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*(${jvq})[[:space:]]*:[[:space:]]*)(\\\\\")${evc}(\\\\\")/\\1\\4***\\6/g")
  done
  exprs+=(-e "s/${pwdeq}/=/g")              # 还原 PWD / OLDPWD 的等号

  # YAML / 配置键值：键名含关键词、冒号后空白再跟值；值到空白 / , / } / ; / 行尾为止，或单 / 双引号串。
  # 只抹值、保留键名与冒号。请求头的 scheme（Basic / Bearer …）原样保留——否则第二段的 Bearer
  # 规则就找不到关键字，后面的令牌会漏出来。
  exprs2=()
  yscheme='(([Bb][Aa][Ss][Ii][Cc]|[Bb][Ee][Aa][Rr][Ee][Rr]|[Dd][Ii][Gg][Ee][Ss][Tt]|[Nn][Ee][Gg][Oo][Tt][Ii][Aa][Tt][Ee])[[:space:]]+)?'
  for k in "${kw[@]}"; do
    exprs2+=(-e "s/(^|[^A-Za-z0-9_.-])([A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[[:space:]]*:[[:space:]]+)${yscheme}(\"[^\"]*\"|'[^']*'|[^ ${nl},};\"']+)/\\1\\2\\3***/g")
  done

  sed -E -e ':a' -e '$!{N;ba' -e '}' -e "s/\\n/${nl}/g" "${exprs[@]}" -e "s/${nl}/\\
/g" |
  # 第二段：令牌前缀、请求头、YAML 键值与 curl -u。
  #   - curl -u / --user：冒号前的用户名不认 $ / {——bash -u "${CLAUDE_CONFIG_DIR:-…}/x" 里的
  #     -u 是 nounset，不是 curl，路径不能被当成 user:pass 抹掉；带引号的 user:pass 按开头那个
  #     引号配对、抹到同一种引号为止（密码里可以有另一种引号）。
  #   - Bearer 与 scheme 之间允许一个或多个空白。
  sed -E \
    -e 's/(^|[^A-Za-z0-9_])sk-[A-Za-z0-9_-]{8,}/\1sk-***/g' \
    -e 's/(^|[^A-Za-z0-9_])sk_(live|test)_[A-Za-z0-9]{8,}/\1sk_***/g' \
    -e 's/(^|[^A-Za-z0-9_])(gh[opusr])_[A-Za-z0-9]{16,}/\1\2_***/g' \
    -e 's/(^|[^A-Za-z0-9_])github_pat_[A-Za-z0-9_]{16,}/\1github_pat_***/g' \
    -e 's/(^|[^A-Za-z0-9_])(xox[abprs]-)[A-Za-z0-9-]{8,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(glpat-)[A-Za-z0-9_-]{16,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(npm_)[A-Za-z0-9]{16,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(AKIA)[0-9A-Z]{16}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])AIza[0-9A-Za-z_-]{30,}/\1AIza***/g' \
    -e 's/(^|[^A-Za-z0-9_])hf_[A-Za-z0-9]{20,}/\1hf_***/g' \
    -e 's/(^|[^A-Za-z0-9_])(bot[0-9]+:)[A-Za-z0-9_-]{20,}/\1\2***/g' \
    -e "s#//[^ \"';]+@#//***@#g" \
    -e "s/([Xx]-[Aa][Pp][Ii]-[Kk][Ee][Yy][ ]*:?[ ]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/(([Aa][Pp][Ii]-[Kk][Ee][Yy]|[Xx]-[Aa][Uu][Tt][Hh]-[Tt][Oo][Kk][Ee][Nn])[ ]*:[ ]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn][ ]*:[ ]*([A-Za-z]+[ ]+)?)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Bb][Ee][Aa][Rr][Ee][Rr][[:space:]]+)([\"'][^\"']*[\"']|[^ \"';]+)/\\1***/g" \
    -e "s/([Bb][Aa][Ss][Ii][Cc] )([\"'][^\"']*[\"']|[^ \"';]+)/\\1***/g" \
    -e "s/(^|[[:space:]])(-u|--user)([[:space:]]*=?[[:space:]]*)([^:[:space:]\"'/\${]+:)(\"[^\"]*\"|'[^']*'|[^ ${nl};\"']+)/\\1\\2\\3\\4***/g" \
    -e "s/(^|[[:space:]])(-u|--user)([[:space:]]*=?[[:space:]]*)(\")([^:[:space:]\"'/\${]+:)[^\"]*(\")/\\1\\2\\3\\4\\5***\\6/g" \
    -e "s/(^|[[:space:]])(-u|--user)([[:space:]]*=?[[:space:]]*)(')([^:[:space:]\"'/\${]+:)[^']*(')/\\1\\2\\3\\4\\5***\\6/g" \
    -e "s/([?&#])([A-Za-z0-9_.-]+)=[^ ;\"&#']+/\\1\\2=***/g" \
    "${exprs2[@]}"
}
