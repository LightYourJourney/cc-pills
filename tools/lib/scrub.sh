# 凭据形态从要显示的任何字符串里抹掉。install.sh 与 tools/doctor.sh 共用这一份；只随仓库提供，
# 不进安装副本；必须保持 bash 3.2 兼容，sed 只用 POSIX ERE（GNU 与 BSD 都要对）。
#
# 覆盖的形态：
# - 令牌前缀：sk-… / sk_live_… / ghp_… 等 GitHub 前缀 / github_pat_… / xoxb-… / glpat-… /
#   npm_… / AKIA… / AIza…（Google）/ hf_…（HuggingFace）（都要求左边界）；
# - 变量：名字以 KEY / TOKEN / PASSWORD / PASSWD / PASSPHRASE / PASS / SECRET / PWD 结尾（可再跟
#   数字或 _数字）；PAT / AUTH / BEARER 只认整名或前面是 _ / -（等号两边可以有空格）；+= 与 = 同样
#   处理；等号后面紧跟空白而前面没有时值为空，后面的词不动（KEY= bash x）；shell 的工作
#   目录变量 PWD / OLDPWD（整名）的值是路径不是密钥，原样保留；
# - 参数：--token / --api-key / --client-secret / --apikey / --passphrase 这类，=值 与空格分隔两种
#   形式；单横线只认 -token / -password / -secret / -key（含 -api-key 这类复合名）；
#   curl 的 -u / --user（-u 可以并在别的短选项后面：-su / -fsSLu）只抹 user:pass 里冒号后的密码
#   （没有冒号就不动）；带引号时按开头那个
#   引号配对抹到同一种引号为止，用户名部分允许 $NAME 与完整的 ${NAME}，但不认未闭合的 ${NAME:-…
#   （免得把 bash -u "${X:-…}/x" 的路径抹掉）；
#   sshpass 后的 -p 值（-p 值 与 -p值）；mysql / mariadb / mysqldump / mysqladmin 后的 -p值（不含
#   空格的才是密码，单独的 -p 是交互式提示）与 --password=值；
# - JSON / Python 片段里键名含 key / token / secret / password / passphrase / pass / pwd / auth 的
#   值：键与值各自的引号可以是单引号或双引号（可混用；键名的引号可带 \" 转义），键名里的关键词
#   前后可以有空格（"db pass"），裸数字值同样抹掉，值是数组时整个抹成 [***]；
# - YAML / 配置键值：键名含同一组关键词、冒号后空白，值是裸词或单 / 双引号串，只抹值；值是数组时
#   整个抹成 [***]；
# - URL 里的 user:pass@ 与 query 参数值 / 请求头 x-api-key / api-key / X-Auth-Token /
#   Authorization（scheme 可有可无；带数字、连字符或下划线的方案名连同后面整段抹）/ Basic … / Bearer …
#   （分隔空白不限一个空格）/ Cookie: a=1; b=2（整段）；Telegram 的 bot<数字>:<令牌>。
#
# 值的边界：到空白（空格、制表符等）、; " ' & 为止（& 在 shell 里结束这个词、在 URL 里是下一个参数，要留下结构）；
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
  local nl=$'\001' dq sq shq sw sw0 cs jv jvq evc v1 v2 uusr k kw yscheme exprs exprs2 pwdeq ck ckv arr
  dq='"([^"\\]|\\.)*("|$)'
  sq="'([^'\\\\]|\\\\.|'')*('|\$)"
  # shell 单引号里反斜杠是字面量，没有转义：'x\' 到第二个引号就结束（JSON / Python / YAML 用上面的 sq）
  shq="'[^']*('|\$)"
  cs='\$\([^)]*\)|`[^`]*`'
  # curl -u 的用户名：普通字符，或 $NAME / 完整的 ${NAME}；未闭合的 ${NAME:-… 不算（见第二段注释）
  uusr='([^:[:space:]"'\''/${]|[$][A-Za-z_][A-Za-z0-9_]*|[$][{][A-Za-z_][A-Za-z0-9_]*[}])+'
  # 引号前允许一个反斜杠：命令在 shell 双引号里时 JSON 写成 \"key\": \"value\"，不认转义就会漏抹
  # 双引号值没闭合（JSON 被截断）时抹到输入末尾，与变量 / --flag 形态一致
  jv='"([^"\\]|\\.)*("|$)'
  jvq='\\?"'                       # 一个引号，前面可带一个反斜杠（shell 双引号里的 \"）
  evc='([^"\\]|\\[^"])*'           # 转义 JSON 的值内容：不吞掉作为结束符的 \"（否则会吃掉后面的结构）
  # 值到空白为止：制表符与空格一样是分隔符（12-10：此前只认空格，A_KEY=v<TAB>bash x 的命令名被并进值里）
  v1="(${dq}|${shq}|${cs}|[^[:space:]${nl};\"&'\\\\]|\\\\.)+"    # 变量：& 也结束这个词
  v2="(${dq}|${shq}|${cs}|[^[:space:]${nl};\"'\\\\]|\\\\.)+"      # --flag：与旧规则一致，& 不终止
  exprs=()

  # shell 的工作目录变量 PWD / OLDPWD（整名）的值是路径不是密钥：先把等号换成占位符，让下面
  # 以 PWD 结尾的变量规则认不出，第一段跑完再还原。前面不是 _ / 字母数字才算整名，
  # 所以 MYSQL_PWD= / DB_PWD= 照常抹（\002 正常配置里不会出现）。左边界是空白、; | & ( " ' 与
  # 换行占位符（第一段把换行换成了 \001，第二行起也得算边界）。
  pwdeq=$'\002'
  exprs=(-e "s/(^|[[:space:];|&(\"'${nl}])(OLDPWD|PWD)([[:space:]]*[+]?)=/\\1\\2\\3${pwdeq}/g")

  # sshpass 的 -p 可留空格，mysql 系的 -p 必须紧接密码。沿用完整的 shell 值匹配，
  # 防止引号内的空格、换行或转义字符把密码截成两段。-p 之前的参数按完整 shell 词匹配（双引号段 /
  # 单引号段 / 普通字符 / 转义的拼接），"db.local" 这类带引号的参数不能挡住后面的 -p；词里可以有
  # | 与 &（2>&1 之后的 -p 也要抹），后面别的命令里的 -p 因此可能多抹，方向保守。sshpass 只认选项（-f / -d / -P 带一个参数词），不是选项的词是要
  # 执行的命令，它后面的 -p（ssh 的端口）不抹。
  sw="(${dq}|${shq}|[^[:space:]${nl};\"'\\\\]|\\\\.)"
  sw0="${sw}*"; sw="${sw}+"
  exprs+=(-e "s/((^|[[:space:]${nl};|&(/])sshpass(([[:space:]]+-[fdP][[:space:]]+${sw})|([[:space:]]+-[A-Za-z]${sw0}))*[[:space:]]+-p[[:space:]]*)${v1}/\\1***/g")
  exprs+=(-e "s/((^|[[:space:]${nl};|&(/])(mysql|mariadb|mysqldump|mysqladmin)([[:space:]]+${sw})*[[:space:]]+-p)${v1}/\\1***/g")

  # 变量名：等号两边可以有空格（aws_secret_access_key = abc），+= 与 = 同样处理。等号后面紧跟
  # 空白而前面没有时值为空，不吞下一个词（12-10 用户裁定：ANTHROPIC_API_KEY= bash x 里 bash 是
  # 命令不是口令；代价是 key= 值 这种写法的口令会漏）。所以每个关键词两条：等号后直接是值；
  # 等号两边都有空白。
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' \
           '[Pp][Aa][Ss][Ss][Ww][Dd]' '[Pp][Aa][Ss][Ss][Pp][Hh][Rr][Aa][Ss][Ee]' \
           '[Pp][Aa][Ss][Ss]' '[Ss][Ee][Cc][Rr][Ee][Tt]' \
           '[Pp][Ww][Dd]'; do
    # 名字以关键词结尾，可再跟数字或 _数字（OPENAI_KEY2= / API_TOKEN_1=）
    exprs+=(-e "s/(${k}(_?[0-9]+)?[[:space:]]*[+]?=)${v1}/\\1***/g")
    exprs+=(-e "s/(${k}(_?[0-9]+)?[[:space:]]+[+]?=)[[:space:]]+${v1}/\\1***/g")
  done
  for k in '[Pp][Aa][Tt]' '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    # 整名，或前面是 _ / - 等非字母数字
    exprs+=(-e "s/((^|[^A-Za-z0-9])${k}[[:space:]]*[+]?=)${v1}/\\1***/g")
    exprs+=(-e "s/((^|[^A-Za-z0-9])${k}[[:space:]]+[+]?=)[[:space:]]+${v1}/\\1***/g")
  done
  # --flag：=值 与空格分隔两种形式
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' \
           '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]' \
           '[Pp][Aa][Ss][Ss][Pp][Hh][Rr][Aa][Ss][Ee]' \
           '[Pp][Aa][Ss][Ss]' '[Pp][Ww][Dd]' \
           '[Ss][Ee][Cc][Rr][Ee][Tt]' '[Pp][Aa][Tt]' \
           '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]+)${v2}/\\1***/g")
  done
  # 单横线的 Go 风格参数（12-10 用户裁定）：只认 -token / -password / -secret / -key 四个关键词
  # （整名，或前面以 - / _ 接上：-api-key），空格分隔的值；-key=值 已由上面的变量规则处理。
  # 左边界必须是行首、空白或引号——ssh-key path 里的 -key 不是参数。openssl -key <路径> 的路径
  # 也会被抹，已接受。
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' \
           '[Ss][Ee][Cc][Rr][Ee][Tt]'; do
    exprs+=(-e "s/((^|[[:space:]${nl}\"'])(-${k}|-[A-Za-z0-9_-]*[_-]${k})[[:space:]]+)${v2}/\\1***/g")
  done
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]+)${v2}/\\1***/g")

  # JSON / Python / YAML 共用的键名关键词：多认一个 auth（Authorization / x-auth-token 等）与
  # passphrase（GPG passphrase 之类）
  kw=('[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Ss][Ee][Cc][Rr][Ee][Tt]' \
      '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]' \
      '[Pp][Aa][Ss][Ss][Pp][Hh][Rr][Aa][Ss][Ee]' \
      '[Pp][Aa][Ss][Ss]' '[Pp][Ww][Dd]' '[Aa][Uu][Tt][Hh]')

  # JSON / Python 片段：键名含关键词（大小写不敏感）时只抹值，键名与冒号保留。键与值各自的
  # 引号可以是单引号或双引号（{"api_key": 'abc'} / {'api_key': "abc"} 都算，混用也不漏），
  # 键名里的关键词前后允许空格（"db pass" / "api key"），裸数字值（{"token": 123456789012345}）
  # 同样抹掉。普通写法与原规则一致；shell 双引号里的 \" 转义写法另用一条规则，值的内容不吞掉
  # 结束的 \"。引号没闭合时 jv / sq 会一直匹配到输入末尾（宁可多抹）。
  # 值是数组时（12-10 用户裁定）整个数组抹成 [***]：元素是引号串（里面可以有 ]）、\" 这类转义
  # 或别的字符，到第一个 ] 为止；没闭合就抹到输入末尾。嵌套数组只抹到内层的 ]。
  arr="\\[([^]\"'\\\\]|\\\\.|${jv}|${sq})*(\\]|\$)"
  for k in "${kw[@]}"; do
    exprs+=(-e "s/([\"'][A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*[\"'][[:space:]]*:[[:space:]]*)${jv}/\\1\"***\"/g")
    exprs+=(-e "s/([\"'][A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*[\"'][[:space:]]*:[[:space:]]*)${sq}/\\1'***'/g")
    exprs+=(-e "s/([\"'][A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*[\"'][[:space:]]*:[[:space:]]*)[0-9]+/\\1***/g")
    exprs+=(-e "s/((${jvq})[A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*(${jvq})[[:space:]]*:[[:space:]]*)[0-9]+/\\1***/g")
    exprs+=(-e "s/((${jvq})[A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*(${jvq})[[:space:]]*:[[:space:]]*)(\\\\\")${evc}(\\\\\"|$)/\\1\\4***\\6/g")
    exprs+=(-e "s/((${jvq}|')[A-Za-z0-9_. -]*${k}[A-Za-z0-9_. -]*(${jvq}|')[[:space:]]*:[[:space:]]*)${arr}/\\1[***]/g")
  done
  exprs+=(-e "s/${pwdeq}/=/g")              # 还原 PWD / OLDPWD 的等号

  # YAML / 配置键值：键名含关键词、冒号后空白再跟值；值到空白 / , / } / ; / 行尾为止，或单 / 双引号串。
  # 只抹值、保留键名与冒号。请求头的 scheme（Basic / Bearer …）原样保留——否则第二段的 Bearer
  # 规则就找不到关键字，后面的令牌会漏出来。
  exprs2=()
  ck="[^[:space:];\"'=]+"                                  # Cookie 的名字
  ckv="=(\"[^\"[:space:]]*\"|[^[:space:];\"']*)"           # =值：值可以是不含空白的双引号串
  yscheme='(([Bb][Aa][Ss][Ii][Cc]|[Bb][Ee][Aa][Rr][Ee][Rr]|[Dd][Ii][Gg][Ee][Ss][Tt]|[Nn][Ee][Gg][Oo][Tt][Ii][Aa][Tt][Ee])[[:space:]]+)?'
  for k in "${kw[@]}"; do
    # 值是数组时整个抹成 [***]（12-11 用户裁定；与第一段 JSON 键的数组同口径）：下面的裸值规则
    # 只抹到开头的 [，api_key: ["v"] 会剩下 ***"v"]。裸值因此不再以 [ 开头，免得把 [***] 又抹成 ***
    exprs2+=(-e "s/(^|[^A-Za-z0-9_.-])([A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[[:space:]]*:[[:space:]]*)${arr}/\\1\\2[***]/g")
    exprs2+=(-e "s/(^|[^A-Za-z0-9_.-])([A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*[[:space:]]*:[[:space:]]+)${yscheme}(${dq}|${sq}|[^[ ${nl},};\"'][^ ${nl},};\"']*)/\\1\\2\\3***/g")
  done

  sed -E -e ':a' -e '$!{N;ba' -e '}' -e "s/\\n/${nl}/g" "${exprs[@]}" -e "s/${nl}/\\
/g" |
  # 第二段：令牌前缀、请求头、YAML 键值、curl -u。
  #   - curl -u / --user：-u 可以并在别的短选项后面（-su / -fsSLu，12-10 用户裁定）；
  #     冒号前的用户名允许 $NAME 与完整的 ${NAME}，但不认未闭合的 ${NAME:-…
  #     ——bash -u "${CLAUDE_CONFIG_DIR:-…}/x" 里的 -u 是 nounset，不是 curl，路径不能被当成
  #     user:pass 抹掉；带引号的 user:pass 按开头那个引号配对、抹到同一种引号为止（密码里可以有
  #     另一种引号）。
  #   - Bearer / Basic 与 scheme、请求头的冒号两侧都允许一个或多个空白（制表符也算）。
  #   - Authorization 后第一个词带数字、连字符或下划线且后面跟空白（Api-Key / AWS4-HMAC-SHA256）：分不清
  #     它是方案还是令牌本身，从它起到引号 / 分号 / 行尾整段抹成 ***（紧跟着的引号串一并抹掉）。
  #     「;名;名,」这种列表里的分号不算结束（AWS4 的 SignedHeaders），否则后面的 Signature 漏出来。
  #   - Cookie 请求头（12-10 用户裁定；Set-Cookie 同样命中）：值整段抹成 ***——第一个词，加上
  #     后面用「; 」接着的 名字=值（a=1; b=2）。「; bash …」这种不是 名字=值 的不算，命令留下。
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
    -e "s/([Xx]-[Aa][Pp][Ii]-[Kk][Ee][Yy][[:space:]]*:?[[:space:]]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/(([Aa][Pp][Ii]-[Kk][Ee][Yy]|[Xx]-[Aa][Uu][Tt][Hh]-[Tt][Oo][Kk][Ee][Nn])[[:space:]]*:[[:space:]]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn][[:space:]]*:[[:space:]]*)[A-Za-z0-9_-]*[0-9_-][A-Za-z0-9_-]*[[:space:]]+(\"[^\"]*\"|'[^']*')?[^\"';]*((;[A-Za-z0-9-]+)+,[^\"';]*)*/\\1***/g" \
    -e "s/([Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn][[:space:]]*:[[:space:]]*([A-Za-z]+[[:space:]]+)?)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Cc][Oo][Oo][Kk][Ii][Ee][[:space:]]*:[[:space:]]*)${ck}(${ckv})?([[:space:]]*;[[:space:]]*${ck}${ckv})*/\\1***/g" \
    -e "s/([Bb][Ee][Aa][Rr][Ee][Rr][[:space:]]+)([\"'][^\"']*[\"']|[^ \"';]+)/\\1***/g" \
    -e "s/([Bb][Aa][Ss][Ii][Cc][[:space:]]+)([\"'][^\"']*[\"']|[^ \"';]+)/\\1***/g" \
    -e "s/(^|[[:space:]])(-[A-Za-z0-9]*u|--user)([[:space:]]*=?[[:space:]]*)(${uusr}:)(\"[^\"]*\"|'[^']*'|[^ ${nl};\"']+)/\\1\\2\\3\\4***/g" \
    -e "s/(^|[[:space:]])(-[A-Za-z0-9]*u|--user)([[:space:]]*=?[[:space:]]*)(\")(${uusr}:)[^\"]*(\")/\\1\\2\\3\\4\\5***\\7/g" \
    -e "s/(^|[[:space:]])(-[A-Za-z0-9]*u|--user)([[:space:]]*=?[[:space:]]*)(')(${uusr}:)[^']*(')/\\1\\2\\3\\4\\5***\\7/g" \
    -e "s/([?&#])([A-Za-z0-9_.-]+)=[^ ;\"&#']+/\\1\\2=***/g" \
    "${exprs2[@]}"
}

# 仅用于用户主动请求的详细输出。默认不让未知类型的凭据进入日志。
command_detail() {
  [ "${VERBOSE:-0}" = 1 ] || return 0
  printf '（命令 %s）' "$(printf '%s' "$1" | scrub)"
}
