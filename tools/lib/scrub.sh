# 凭据形态从要显示的任何字符串里抹掉。install.sh 与 tools/doctor.sh 共用这一份（此前只有 doctor
# 有，安装器的 --check 把 settings 里的命令行原样打印）。只随仓库提供，不进安装副本；
# 必须保持 bash 3.2 兼容，sed 只用 POSIX ERE（GNU 与 BSD 都要对）。
#
# 其余内容原样保留（否则用户没法照着修）。认的形态见 docs/DECISIONS.md「凭据过滤在显示层」。
# *_KEY= / *_TOKEN= 等的值到空白、; " ' & 为止（& 在 shell 里结束这个词、在 URL 里是下一个参数，
# 要留下结构）；# 在词中间是字面字符，不能截断。Authorization 的 scheme 可有可无。
#
# 两段 sed：第一段把整个输入当一行处理（换行暂存为 ^A），只负责「值」可能带引号 / 转义 / 跨行的
# 规则（变量、--flag、JSON）；第二段逐行处理令牌前缀与请求头，保持它们原来的逐行语义。
# 「值」= 双引号段（可含 \" 转义）/ 单引号段 / $(…) / 反引号 / 转义字符 / 其余非终止字符的任意拼接；
# 引号没闭合就抹到输入末尾——宁可多抹，不能把半截凭据留在屏幕上。
#
# 边界（11-30 名单扩充时定的）：漏抹的代价是密钥被贴进 issue，误抹只是多几个星号。
# - 变量名以 KEY / TOKEN / PASSWORD / PASSWD / SECRET 结尾就抹（MYKEY= / DBPASSWORD= 都算，
#   代价是 monkey= 这类也被抹）；PAT / AUTH / BEARER 太短，只认整名或前面是 _ / -
#   （COMPAT= / EXPAT= / OAUTH_URL= / AUTHOR= / PATH= 不算）。
# - --flag 是这一轮新加的覆盖面，命令行里普通参数多，边界收紧：整名、关键词前是 - / _，或以
#   apikey 结尾；--keyboard / --tokenizer / --monkey 不算。
scrub() {
  local nl=$'\001' dq sq cs jv v1 v2 k exprs
  dq='"([^"\\]|\\.)*("|$)'
  sq="'[^']*('|\$)"
  cs='\$\([^)]*\)|`[^`]*`'
  jv='"([^"\\]|\\.)*"'
  v1="(${dq}|${sq}|${cs}|[^ ${nl};\"&'\\\\]|\\\\.)+"    # 变量：& 也结束这个词
  v2="(${dq}|${sq}|${cs}|[^ ${nl};\"'\\\\]|\\\\.)+"      # --flag：与旧规则一致，& 不终止
  exprs=()

  # 变量名：等号两边可以有空格（aws_secret_access_key = abc）
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' \
           '[Pp][Aa][Ss][Ss][Ww][Dd]' '[Ss][Ee][Cc][Rr][Ee][Tt]'; do
    exprs+=(-e "s/(${k}[[:space:]]*=)[[:space:]]*${v1}/\\1***/g")      # 名字以关键词结尾
  done
  for k in '[Pp][Aa][Tt]' '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    exprs+=(-e "s/((^|[^A-Za-z0-9])${k}[[:space:]]*=)[[:space:]]*${v1}/\\1***/g")   # 整名，或前面是 _ / - 等非字母数字
  done
  # --flag：=值 与空格分隔两种形式
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' \
           '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]' \
           '[Ss][Ee][Cc][Rr][Ee][Tt]' '[Pp][Aa][Tt]' \
           '[Aa][Uu][Tt][Hh]' '[Bb][Ee][Aa][Rr][Ee][Rr]'; do
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
    exprs+=(-e "s/((--${k}|--[A-Za-z0-9_-]*[_-]${k})[[:space:]]+)${v2}/\\1***/g")
  done
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]*=[[:space:]]*)${v2}/\\1***/g")
  exprs+=(-e "s/(--[A-Za-z0-9_-]*[Aa][Pp][Ii][Kk][Ee][Yy][[:space:]]+)${v2}/\\1***/g")

  # JSON 片段：键名含 key / token / secret / password（大小写不敏感）时只抹带引号的值，键名保留
  for k in '[Kk][Ee][Yy]' '[Tt][Oo][Kk][Ee][Nn]' '[Ss][Ee][Cc][Rr][Ee][Tt]' \
           '[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]' '[Pp][Aa][Ss][Ss][Ww][Dd]'; do
    exprs+=(-e "s/(\"[A-Za-z0-9_.-]*${k}[A-Za-z0-9_.-]*\"[[:space:]]*:[[:space:]]*)${jv}/\\1\"***\"/g")
  done

  sed -E -e ':a' -e '$!{N;ba' -e '}' -e "s/\\n/${nl}/g" "${exprs[@]}" -e "s/${nl}/\\
/g" |
  sed -E \
    -e 's/(^|[^A-Za-z0-9_])sk-[A-Za-z0-9_-]{8,}/\1sk-***/g' \
    -e 's/(^|[^A-Za-z0-9_])sk_(live|test)_[A-Za-z0-9]{8,}/\1sk_***/g' \
    -e 's/(^|[^A-Za-z0-9_])(gh[opusr])_[A-Za-z0-9]{16,}/\1\2_***/g' \
    -e 's/(^|[^A-Za-z0-9_])github_pat_[A-Za-z0-9_]{16,}/\1github_pat_***/g' \
    -e 's/(^|[^A-Za-z0-9_])(xox[abprs]-)[A-Za-z0-9-]{8,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(glpat-)[A-Za-z0-9_-]{16,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(npm_)[A-Za-z0-9]{16,}/\1\2***/g' \
    -e 's/(^|[^A-Za-z0-9_])(AKIA)[0-9A-Z]{16}/\1\2***/g' \
    -e "s#//[^ \"';]+@#//***@#g" \
    -e "s/([Xx]-[Aa][Pp][Ii]-[Kk][Ee][Yy][ ]*:?[ ]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/(([Aa][Pp][Ii]-[Kk][Ee][Yy]|[Xx]-[Aa][Uu][Tt][Hh]-[Tt][Oo][Kk][Ee][Nn])[ ]*:[ ]*)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn][ ]*:[ ]*([A-Za-z]+[ ]+)?)([\"'][^\"']*[\"']|[^ \";']+)/\\1***/g" \
    -e "s/([Bb][Ee][Aa][Rr][Ee][Rr] )([\"'][^\"']*[\"']|[^ \"';]+)/\\1***/g" \
    -e "s/([?&#])([A-Za-z0-9_.-]+)=[^ ;\"&#']+/\\1\\2=***/g"
}
