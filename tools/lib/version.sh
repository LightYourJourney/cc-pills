# install.sh 与 doctor 共用的依赖版本比较，兼容 bash 3.2。
ver_ge() {
  local major minor min_major min_minor
  set -- "${1#jq-}" "$2"     # jq --version 原样输出带 jq- 前缀
  # 只比较数字前缀；预发布 / 构建后缀不参与比较，但要放行：jq 1.7rc1 是真实发布过的版本，
  # 只认「-后缀」会把它同时在安装器与 doctor 里拒掉
  [[ $1 =~ ^([0-9]+)([.]([0-9]+))?([.][0-9]+)?([[:alpha:]+-][[:alnum:].+-]*)?$ ]] || return 1
  major=${BASH_REMATCH[1]}; minor=${BASH_REMATCH[3]:-0}
  min_major=${2%%.*}; min_minor=${2#*.}; [ "$min_minor" = "$2" ] && min_minor=0
  [[ $min_major =~ ^[0-9]+$ && $min_minor =~ ^[0-9]+$ ]] || return 1
  [ "$major" -gt "$min_major" ] || { [ "$major" -eq "$min_major" ] && [ "$minor" -ge "$min_minor" ]; }
}
