/* Bot 工作台（R4，au-rt-ui）。只新建本文件，不改看板 html、bot-cluster.js 等任何既有文件。
 * 挂接（只读观察，不包装原函数）：
 *   · 选中 Bot：bot-cluster.js 的 Eo(cardId) → Zt() 渲染 #botsRoot .bo-detail（class bo-on，dt「身份卡」「团队」）。
 *     本文件用 MutationObserver 观察该面板；出现新的身份卡时打开「Bot 工作台」抽屉。
 *   · 团队房间：点击 #botsRoot .bo-bottom .bo-card（房间卡，原逻辑 Io(teamId) 照常执行）时打开「群聊」占位抽屉。
 *     画布上的房间名牌是 canvas 绘制，外部无法命中测试，本文件不处理。
 * 访问后端：全部经看板的 api('/api/bot-runtime/...')；SSE 用 fetch + ReadableStream，带与 api() 相同的 Bearer（authKey()）。
 * 安全：后端返回的文本一律 textContent 或 input.value，不拼 innerHTML；不引入外部库或 CDN；样式前缀 .bwb-。
 */
(function () {
  'use strict';
  if (window.BotWorkbench) return;

  var RT = '/api/bot-runtime';
  var MODELS = ['gpt-6.1-sol', 'claude-haiku-5-5', 'claude-sonnet-5-5'];
  var STATE_LABEL = {
    LOADING: '读取中', UNKNOWN: '状态未知', NOT_REGISTERED: '未登记', IDLE: '空闲', STARTING: '启动中',
    RUNNING: '运行中', WAITING_APPROVAL: '等待审批', FAILED_RECOVERABLE: '失败（可续接）', FAILED_TERMINAL: '失败（需处理）'
  };
  var BUSY = { STARTING: true, RUNNING: true, WAITING_APPROVAL: true };
  /* 两档（R1 Round 2 / profiles.js）：workspace 命令与联网直接拒绝；workspace+cmd+web 逐次审批 */
  var TOOL_PROFILES = [
    { v: 'workspace', t: '仅工作区（命令与联网直接拒绝）' },
    { v: 'workspace+cmd+web', t: '工作区 + 命令 + 联网（逐次审批）' },
    { v: 'full', t: '整机读写 + 命令 + 联网（文件不限工作区；命令与联网逐次审批）' }
  ];
  var POLL_MS = 10000, DIR_TTL_MS = 60000, OUT_MAX = 4000, SHOW_MAX = 6000, DEL_ARM_MS = 5000;
  var TEMP_POLL_MS = 15000, TEMP_TICK_MS = 60000, TEMP_LS = 'bwb.tempRooms.collapsed', TEMP_FLASH_MS = 3000, TEMP_HI_MS = 1500;
  var IMG_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
  var IMG_ACCEPT = IMG_TYPES.join(',');
  var IMG_MAX = 4, IMG_BYTES = 2 * 1024 * 1024;
  /* 文件附件（上传）：每条消息最多 10 个，单个 ≤ 20 MB；消息里用 [附件 名](upload://id) 标记 */
  var UP_MAX = 10, UP_BYTES = 20 * 1024 * 1024;
  var ATT_SRC = '\\[附件 ([^\\]\\n]{1,160})\\]\\(upload:\\/\\/(up_[0-9a-f]{16})\\)';
  var IMG_EXT_RE = /\.(png|jpe?g|webp|gif)$/i;
  var ASM_MAX = 50;
  var MODE_LABEL = { chat: '对话', plan: '计划', goal: '目标' };
  var MODE_HINT = {
    chat: '回车发送：不 @ 所有人都回，@ 谁只有谁回；输入 /stop 停止所有 Bot',
    plan: '计划模式：写下要办的事，牵头人先出计划，你确认后逐步执行',
    goal: '目标模式：写下目标，团队自己拆步骤并持续推进，做完等你验收'
  };
  var PLAN_STATUS = { draft: '待确认', active: '进行中', paused: '已暂停', acceptance: '等你验收', done: '已完成', cancelled: '已取消' };
  var STEP_STATUS = { pending: '未开始', running: '进行中', done: '完成', blocked: '受阻' };
  var PLAN_ACTIONS = {
    draft: [['approve', '确认执行'], ['cancel', '取消']],
    active: [['pause', '暂停'], ['cancel', '取消']],
    paused: [['resume', '继续'], ['cancel', '取消']],
    acceptance: [['confirm', '验收通过'], ['rework', '打回返工']]
  };
  var PRIMARY_ACTS = { approve: true, resume: true, confirm: true };
  var RP_MAX = 8;
  var RP_STRATS = [
    { v: 'failover', t: '故障转移', h: '前面的失败才用后面的：平时只用第 1 条；它报错、超时或返回空时，才依次换下一条。最省钱也最稳。' },
    { v: 'spread', t: '轮流', h: '几条轮着用：启用的路由按顺序轮流分担，某条失败会换别的路由再试。' }
  ];
  var PLAN_DONE = {
    approve: '已确认执行，计划开始推进。', pause: '已暂停。', resume: '已继续。', cancel: '计划已取消。',
    confirm: '已验收通过。', rework: '已打回返工，牵头人将按说明补充步骤。'
  };
  var CSS = [
    '#bwbRoot{font-family:var(--f-body,system-ui,sans-serif);color:var(--text-1,#e6e6ea);font-size:13px}',
    '#bwbRoot *{box-sizing:border-box}',
    '.bwb-drawer{position:fixed;top:0;right:0;bottom:0;width:min(var(--drawer,452px),100vw);z-index:36;display:flex;flex-direction:column;background:var(--ink-1,#18181b);border-left:1px solid var(--line-2,rgba(255,255,255,.12));box-shadow:-30px 0 60px rgba(0,0,0,.45)}',
    '.bwb-drawer[hidden]{display:none}',
    '.bwb-drawer.bwb-open{animation:bwbIn .22s var(--ease,ease)}',
    '@keyframes bwbIn{from{opacity:0;transform:translateX(14px)}to{opacity:1;transform:none}}',
    '.bwb-head{position:relative;padding:16px 18px 12px;border-bottom:1px solid var(--line,rgba(255,255,255,.07))}',
    '.bwb-head::before{content:"";position:absolute;left:0;top:0;width:64px;height:1px;background:var(--brass,#e2b25c)}',
    '.bwb-kick{display:flex;gap:8px;align-items:center;font:500 10.5px/1 var(--f-mono,monospace);letter-spacing:.14em;color:var(--text-3,#74747f);text-transform:uppercase}',
    '.bwb-id{letter-spacing:0;text-transform:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:240px}',
    '.bwb-title{margin:8px 0 0;padding-right:150px;font:600 19px/1.3 var(--f-serif,serif);word-break:break-word}',
    '.bwb-pill{position:absolute;right:48px;top:14px;font:500 10.5px/1 var(--f-mono,monospace);padding:5px 8px;border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-2,#a9a9b3);white-space:nowrap}',
    '.bwb-pill[data-s="RUNNING"]{border-color:var(--brass-line,rgba(226,178,92,.42));color:var(--brass-2,#f3cf8a)}',
    '.bwb-pill[data-s="WAITING_APPROVAL"]{border-color:var(--warn,#fab219);color:var(--warn,#fab219)}',
    '.bwb-pill[data-s="FAILED_RECOVERABLE"],.bwb-pill[data-s="FAILED_TERMINAL"]{border-color:var(--crit,#d03b3b);color:#f0a0a0}',
    '.bwb-x{position:absolute;right:12px;top:12px;width:30px;height:30px;background:none;border:0;color:var(--text-3,#74747f);font-size:20px;line-height:1;cursor:pointer}',
    '.bwb-x:hover{color:var(--text-1,#e6e6ea)}',
    '.bwb-tabs{display:flex;border-bottom:1px solid var(--line,rgba(255,255,255,.07))}',
    '.bwb-tab{flex:1;height:38px;background:none;border:0;border-bottom:2px solid transparent;color:var(--text-3,#74747f);font:500 12.5px var(--f-body,system-ui,sans-serif);cursor:pointer}',
    '.bwb-tab.bwb-on{color:var(--brass-2,#f3cf8a);border-bottom-color:var(--brass,#e2b25c)}',
    '.bwb-notice{margin:8px 18px 0;padding:8px 10px;border:1px solid var(--line-2,rgba(255,255,255,.12));font-size:12px;color:var(--text-2,#a9a9b3);white-space:pre-wrap;word-break:break-word}',
    '.bwb-notice[hidden]{display:none}',
    '.bwb-err{border-color:rgba(208,59,59,.6)!important;color:#f0a0a0!important}',
    '.bwb-warn{border-color:rgba(250,178,25,.5)!important;color:var(--warn,#fab219)!important}',
    '.bwb-ok{border-color:var(--brass-line,rgba(226,178,92,.42))!important;color:var(--brass-2,#f3cf8a)!important}',
    '.bwb-pane{flex:1;min-height:0;display:flex;flex-direction:column;gap:8px;padding:12px 18px;overflow:auto}',
    '.bwb-pane[hidden]{display:none}',
    '.bwb-pane[data-pane="chat"]{overflow:hidden}',
    '.bwb-bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
    '.bwb-bar .bwb-muted{flex:1;min-width:0}',
    '.bwb-log{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:10px;padding:4px 2px}',
    '.bwb-msg{display:flex;flex-direction:column;max-width:94%}',
    '.bwb-msg.bwb-user{align-self:flex-end;background:var(--ink-3,#25252a);border:1px solid var(--line-2,rgba(255,255,255,.12));padding:8px 10px}',
    '.bwb-msg.bwb-assistant{align-self:stretch;max-width:100%;background:rgba(255,255,255,.025);border:1px solid var(--line-2,rgba(255,255,255,.1));border-left:3px solid var(--bwb-c,rgba(226,178,92,.6));padding:10px 12px}',
    '.bwb-log{gap:14px}',
    '.bwb-mh{display:flex;align-items:center;gap:8px;margin-bottom:8px}',
    '.bwb-mh .bwb-who{margin:0;font-size:12px;color:var(--text-1,#e6e6ea);letter-spacing:0}',
    '.bwb-mh .bwb-meta{font:500 10.5px/1 var(--f-mono,monospace);color:var(--text-3,#74747f)}',
    '.bwb-av{flex:none;width:26px;height:26px;border-radius:50%;display:flex;align-items:center;justify-content:center;font:600 12px/1 var(--f-body,sans-serif);color:#fff;background:var(--bwb-c,#555)}',
    '.bwb-body.bwb-md{white-space:normal}',
    '.bwb-md p{margin:0 0 8px;white-space:pre-wrap}',
    '.bwb-md>:last-child{margin-bottom:0}',
    '.bwb-md h4{margin:10px 0 6px;font:600 13px/1.4 var(--f-body,sans-serif);color:var(--brass,#e2b25c)}',
    '.bwb-md h4:first-child{margin-top:0}',
    '.bwb-md ul,.bwb-md ol{margin:0 0 8px;padding-left:20px}',
    '.bwb-md li{margin:2px 0}',
    '.bwb-md blockquote{margin:0 0 8px;padding:4px 10px;border-left:2px solid var(--line-2,rgba(255,255,255,.2));color:var(--text-2,#a8a8b3)}',
    '.bwb-md code{font:12px/1.4 var(--f-mono,monospace);background:rgba(255,255,255,.07);padding:1px 4px}',
    '.bwb-md hr{border:0;border-top:1px solid var(--line-2,rgba(255,255,255,.12));margin:8px 0}',
    '.bwb-msg.bwb-tool-wrap{align-self:stretch;max-width:100%}',
    '.bwb-who{font:500 10.5px/1 var(--f-mono,monospace);color:var(--text-3,#74747f);margin-bottom:5px;letter-spacing:.06em}',
    '.bwb-body{white-space:pre-wrap;word-break:break-word;line-height:1.6}',
    '.bwb-tool{border:1px solid var(--line-2,rgba(255,255,255,.12));background:rgba(255,255,255,.02)}',
    '.bwb-tool-s{display:flex;gap:8px;align-items:baseline;padding:7px 9px;cursor:pointer;list-style:none;min-width:0}',
    '.bwb-tool-s::-webkit-details-marker{display:none}',
    '.bwb-tool-s b{flex:none;color:var(--brass-2,#f3cf8a);font-weight:600}',
    '.bwb-tool-sum{color:var(--text-2,#a9a9b3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}',
    '.bwb-tool-r{padding:0 9px 9px;display:flex;flex-direction:column;gap:4px}',
    '.bwb-pre{margin:6px 0 0;padding:8px;background:var(--ink-0,#111113);border:1px solid var(--line,rgba(255,255,255,.07));font:11.5px/1.5 var(--f-mono,monospace);white-space:pre-wrap;word-break:break-all;max-height:260px;overflow:auto;color:var(--text-2,#a9a9b3)}',
    '.bwb-tool-r .bwb-pre{margin:0}',
    '.bwb-comp{display:flex;gap:8px;align-items:flex-end;padding-top:8px;border-top:1px solid var(--line,rgba(255,255,255,.07))}',
    '.bwb-inp{width:100%;background:var(--ink-0,#111113);color:var(--text-1,#e6e6ea);border:1px solid var(--line-2,rgba(255,255,255,.12));padding:7px 9px;font:inherit;border-radius:0}',
    '.bwb-inp:focus{outline:none;border-color:var(--brass-line,rgba(226,178,92,.42))}',
    '.bwb-comp .bwb-inp{flex:1;resize:none;min-height:44px}',
    '.bwb-ta{min-height:180px;font-family:var(--f-mono,monospace);font-size:12px;line-height:1.5;resize:vertical}',
    '.bwb-field{display:flex;flex-direction:column;gap:5px}',
    '.bwb-lbl{font:500 11.5px var(--f-body,system-ui,sans-serif);color:var(--text-2,#a9a9b3)}',
    '.bwb-form{display:flex;flex-direction:column;gap:12px}',
    '.bwb-form fieldset{border:1px solid var(--line-2,rgba(255,255,255,.12));padding:8px 10px;display:flex;flex-direction:column;gap:6px}',
    '.bwb-form legend{font:500 11.5px var(--f-body,system-ui,sans-serif);color:var(--text-2,#a9a9b3);padding:0 4px}',
    '.bwb-radio,.bwb-check{display:flex;gap:8px;align-items:flex-start;font-size:12.5px;color:var(--text-1,#e6e6ea)}',
    '.bwb-radio span,.bwb-check span{color:var(--text-2,#a9a9b3)}',
    '.bwb-muted{color:var(--text-3,#74747f);font-size:11.5px;line-height:1.5}',
    '.bwb-note{margin:0;font-size:12px;line-height:1.5;color:var(--text-2,#a9a9b3);white-space:pre-wrap;word-break:break-word}',
    '.bwb-note.bwb-err{color:#f0a0a0}',
    '.bwb-note.bwb-ok{color:var(--brass-2,#f3cf8a)}',
    '.bwb-note.bwb-warn{color:var(--warn,#fab219)}',
    '.bwb-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}',
    '.bwb-li{border:1px solid var(--line-2,rgba(255,255,255,.12));padding:10px;background:rgba(255,255,255,.02);display:flex;flex-direction:column;gap:5px}',
    '.bwb-ed{border:1px solid var(--brass-line,rgba(226,178,92,.42));padding:10px;display:flex;flex-direction:column;gap:8px}',
    '.bwb-ed[hidden]{display:none}',
    '.bwb-acts{display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap}',
    '.bwb-btn{height:30px;padding:0 11px;background:var(--ink-3,#25252a);color:var(--text-1,#e6e6ea);border:1px solid var(--line-2,rgba(255,255,255,.12));font:500 12px var(--f-body,system-ui,sans-serif);cursor:pointer;white-space:nowrap}',
    '.bwb-btn:hover{border-color:var(--brass-line,rgba(226,178,92,.42))}',
    '.bwb-btn:disabled{opacity:.45;cursor:default}',
    '.bwb-primary{background:var(--brass,#e2b25c);border-color:var(--brass,#e2b25c);color:var(--ink-0,#111113);font-weight:600}',
    '.bwb-primary:hover{background:var(--brass-2,#f3cf8a);color:var(--ink-0,#111113)}',
    '.bwb-danger{color:#f0a0a0;border-color:rgba(208,59,59,.5)}',
    '.bwb-room .bwb-pad{padding:14px 18px;display:flex;flex-direction:column;gap:8px;font-size:12.5px;line-height:1.6;color:var(--text-2,#a9a9b3)}',
    '.bwb-dock{position:fixed;right:16px;bottom:16px;z-index:38;display:flex;flex-direction:column;align-items:flex-end;gap:8px}',
    '#bwbRoot.bwb-shift .bwb-dock{right:calc(min(var(--drawer,452px),100vw) + 16px)}',
    '.bwb-badge{height:34px;padding:0 12px;background:rgba(14,14,20,.92);border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-2,#a9a9b3);font:500 12px var(--f-mono,monospace);cursor:pointer}',
    '.bwb-badge.bwb-hot{border-color:var(--brass,#e2b25c);color:var(--brass-2,#f3cf8a);animation:bwbPulse 2.4s ease-in-out 3}',
    '@keyframes bwbPulse{0%,100%{box-shadow:0 0 0 0 rgba(226,178,92,0)}50%{box-shadow:0 0 0 4px rgba(226,178,92,.14)}}',
    '.bwb-badge.bwb-err-state{color:#f0a0a0}',
    '.bwb-pill2{height:30px;padding:0 10px;background:var(--ink-3,#25252a);border:1px solid var(--brass-line,rgba(226,178,92,.42));color:var(--brass-2,#f3cf8a);font:500 11.5px var(--f-body,system-ui,sans-serif);cursor:pointer;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.bwb-pill2[hidden]{display:none}',
    '.bwb-appr{width:min(440px,calc(100vw - 32px));max-height:62vh;overflow:auto;display:flex;flex-direction:column;gap:8px;padding:12px;background:rgba(12,15,20,.97);border:1px solid var(--line-2,rgba(255,255,255,.12));box-shadow:0 18px 40px rgba(0,0,0,.5)}',
    '.bwb-appr[hidden]{display:none}',
    '.bwb-appr-h{display:flex;gap:8px;align-items:center}',
    '.bwb-appr-h b{flex:1;font-size:13px}',
    '.bwb-apl{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}',
    '.bwb-ap{border:1px solid var(--line-2,rgba(255,255,255,.12));padding:10px;display:flex;flex-direction:column;gap:6px}',
    '.bwb-ap-h{display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
    '.bwb-chip{font:500 10.5px var(--f-mono,monospace);border:1px solid var(--brass-line,rgba(226,178,92,.42));color:var(--brass-2,#f3cf8a);padding:2px 6px}',
    '.bwb-cmd{max-height:160px;color:var(--text-1,#e6e6ea)}',
    '.bwb-empty{color:var(--text-3,#74747f);font-size:12px;padding:8px 0}',
    '.bwb-room .bwb-title{padding-right:40px}',
    '.bwb-teambtn{position:absolute;right:126px;top:13px;height:26px;padding:0 9px;font-size:11.5px}',
    '.bwb-members{display:flex;flex-wrap:wrap;gap:6px;padding:0 18px}',
    '.bwb-room > .bwb-note{padding:6px 18px 0;margin:0}',
    '.bwb-more{margin:6px auto 0}',
    '.bwb-members span{font:500 11px var(--f-mono,monospace);border:1px solid var(--line-2,rgba(255,255,255,.12));padding:3px 6px;color:var(--text-2,#a9a9b3)}',
    '.bwb-rlog{padding:8px 18px}',
    '.bwb-more{align-self:center;height:26px;font-size:11.5px}',
    '.bwb-sys{align-self:center;font:500 11px/1.5 var(--f-mono,monospace);color:var(--warn,#fab219);border:1px dashed rgba(250,178,25,.45);padding:4px 8px;max-width:90%;white-space:pre-wrap;word-break:break-word}',
    '.bwb-typing{min-height:16px;padding:0 18px;font:500 11px var(--f-mono,monospace);color:var(--brass-2,#f3cf8a)}',
    '.bwb-rcol{position:relative;display:flex;gap:8px;align-items:flex-end;padding:8px 18px 14px;border-top:1px solid var(--line,rgba(255,255,255,.07))}',
    '.bwb-rcol .bwb-inp{flex:1;resize:none;min-height:44px}',
    '.bwb-mention{position:absolute;left:18px;right:18px;bottom:calc(100% - 4px);list-style:none;margin:0;padding:4px;background:rgba(12,15,20,.98);border:1px solid var(--line-2,rgba(255,255,255,.12));max-height:220px;overflow:auto;z-index:2}',
    '.bwb-mention[hidden]{display:none}',
    '.bwb-slash{left:0;right:0;max-height:300px}',
    '.bwb-skilltok{color:#7ee0a1;background:rgba(126,224,161,.12);border-bottom:1px solid rgba(126,224,161,.6);padding:0 3px;font-weight:600}',
    '.bwb-plus{flex:none;width:34px;min-height:44px;padding:0;font:600 20px/1 var(--f-body,sans-serif)}',
    '.bwb-skp{position:absolute;left:0;right:0;bottom:calc(100% - 4px);background:rgba(12,15,20,.98);border:1px solid var(--line-2,rgba(255,255,255,.12));padding:6px;z-index:3;display:flex;flex-direction:column;gap:6px}',
    '.bwb-skp[hidden]{display:none}',
    '.bwb-skp .bwb-inp{min-height:0;height:32px;resize:none}',
    '.bwb-skp ul{list-style:none;margin:0;padding:0;max-height:260px;overflow:auto}',
    '.bwb-rcol .bwb-skp{left:18px;right:18px}',
    '.bwb-slash .bwb-mi{display:flex;gap:10px;align-items:baseline}',
    '.bwb-slash .bwb-mi b{flex:none;max-width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.bwb-slash .bwb-mi .bwb-muted{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.bwb-mi{display:flex;gap:8px;align-items:baseline;padding:6px 8px;cursor:pointer}',
    '.bwb-mi[aria-selected="true"]{background:rgba(226,178,92,.13)}',
    '.bwb-mi .bwb-muted{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.bwb-tbl{font-size:12px}',
    '.bwb-thumbs{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}',
    '.bwb-thumbs[hidden]{display:none}',
    '.bwb-rthumbs{padding:6px 18px 0}',
    '.bwb-th{position:relative;width:52px;height:52px;flex:none;border:1px solid var(--line-2,rgba(255,255,255,.12));background:var(--ink-0,#111113)}',
    '.bwb-th img{display:block;width:100%;height:100%;object-fit:cover}',
    '.bwb-th-x{position:absolute;right:-7px;top:-7px;width:20px;height:20px;padding:0;background:var(--ink-3,#25252a);border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-1,#e6e6ea);font:500 13px/1 var(--f-body,system-ui,sans-serif);cursor:pointer}',
    '.bwb-th-x:hover{color:#f0a0a0;border-color:rgba(208,59,59,.6)}',
    '.bwb-th-x:disabled{opacity:.4;cursor:default}',
    '.bwb-atts{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}',
    '.bwb-attl{display:block;max-width:220px}',
    '.bwb-att{display:block;max-width:220px;width:auto;height:auto;border:1px solid var(--line-2,rgba(255,255,255,.12));cursor:zoom-in}',
    '.bwb-dockrow{display:flex;gap:8px;align-items:center}',
    '.bwb-tm{border:1px solid var(--line-2,rgba(255,255,255,.12));padding:8px 10px;display:flex;flex-direction:column;gap:6px}',
    '.bwb-tm-h{display:flex;gap:8px;align-items:center}',
    '.bwb-tm-h .bwb-check{flex:1;min-width:0}',
    '.bwb-tm-mem{list-style:none;margin:0;padding:0 0 0 24px;display:flex;flex-direction:column;gap:4px}',
    '.bwb-modes{display:flex;gap:6px;padding:8px 18px 0}',
    '.bwb-mode{flex:1;height:28px;background:var(--ink-3,#25252a);border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-2,#a9a9b3);font:500 12px var(--f-body,system-ui,sans-serif);cursor:pointer}',
    '.bwb-mode:hover{border-color:var(--brass-line,rgba(226,178,92,.42))}',
    '.bwb-mode.bwb-on{color:var(--brass-2,#f3cf8a);border-color:var(--brass,#e2b25c);background:rgba(226,178,92,.1)}',
    '.bwb-mode:disabled{opacity:.45;cursor:default}',
    '.bwb-plan{margin:8px 18px 0;border:1px solid var(--line-2,rgba(255,255,255,.12));background:rgba(255,255,255,.015)}',
    '.bwb-plan-s{list-style:none;padding:7px 10px;cursor:pointer;font:500 12px var(--f-body,system-ui,sans-serif);color:var(--text-2,#a9a9b3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.bwb-plan-s::-webkit-details-marker{display:none}',
    '.bwb-plan-s::before{content:"▸";display:inline-block;width:12px;color:var(--text-3,#74747f);font-size:10px}',
    '.bwb-plan[open] > .bwb-plan-s::before{content:"▾"}',
    '.bwb-plan-body{display:flex;flex-direction:column;gap:8px;padding:0 10px 10px;max-height:46vh;overflow:auto}',
    '.bwb-plan-h{display:flex;gap:6px;align-items:center;flex-wrap:wrap}',
    '.bwb-st{font:500 10.5px/1 var(--f-mono,monospace);padding:4px 6px;border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-2,#a9a9b3);white-space:nowrap}',
    '.bwb-st[data-s="active"],.bwb-st[data-s="acceptance"]{border-color:var(--brass-line,rgba(226,178,92,.42));color:var(--brass-2,#f3cf8a)}',
    '.bwb-st[data-s="paused"]{border-color:rgba(250,178,25,.5);color:var(--warn,#fab219)}',
    '.bwb-st[data-s="done"],.bwb-st[data-s="cancelled"]{color:var(--text-3,#74747f)}',
    '.bwb-goal{margin:0;font:600 13px/1.5 var(--f-serif,serif);display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word}',
    '.bwb-plan-acts{justify-content:flex-start}',
    '.bwb-rw{display:flex;flex-direction:column;gap:6px}',
    '.bwb-steps{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px}',
    '.bwb-step{position:relative;display:flex;gap:8px;align-items:flex-start;padding:6px 8px 6px 10px;border:1px solid var(--line,rgba(255,255,255,.07));background:rgba(255,255,255,.012);min-width:0}',
    '.bwb-step.bwb-run{border-color:var(--brass-line,rgba(226,178,92,.42))}',
    '.bwb-step.bwb-run::before{content:"";position:absolute;left:-1px;top:-1px;bottom:-1px;width:3px;background:var(--brass,#e2b25c)}',
    '.bwb-step-no{flex:none;min-width:16px;font:500 11px/1.6 var(--f-mono,monospace);color:var(--text-3,#74747f)}',
    '.bwb-step-b{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}',
    '.bwb-step-t{font-size:12.5px;line-height:1.5;word-break:break-word}',
    '.bwb-step-m{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;font:500 10.5px/1.4 var(--f-mono,monospace);color:var(--text-3,#74747f)}',
    '.bwb-step-st[data-s="running"]{color:var(--brass-2,#f3cf8a)}',
    '.bwb-step-st[data-s="blocked"]{color:#f0a0a0}',
    '.bwb-step-st[data-s="done"]{color:var(--text-2,#a9a9b3)}',
    '.bwb-step-n{font-size:11.5px;line-height:1.5;color:var(--text-3,#74747f);word-break:break-word;white-space:pre-wrap}',
    '.bwb-prog{position:relative;height:3px;background:var(--line-2,rgba(255,255,255,.12))}',
    '.bwb-prog i{position:absolute;left:0;top:0;bottom:0;background:var(--brass,#e2b25c)}',
    '.bwb-psum{margin:0;font-size:12px;line-height:1.6;color:var(--text-2,#a9a9b3);white-space:pre-wrap;word-break:break-word}',
    '.bwb-temp{position:fixed;left:calc(var(--rail,76px) + 16px);bottom:146px;width:260px;max-height:calc(100vh - 220px);z-index:34;display:flex;flex-direction:column;background:rgba(14,14,20,.94);border:1px solid var(--line-2,rgba(255,255,255,.12));box-shadow:0 12px 30px rgba(0,0,0,.4)}',
    '.bwb-temp[hidden]{display:none}',
    '@media (max-width:860px){.bwb-temp{left:16px;bottom:200px}}',
    '.bwb-temp-h{display:flex;align-items:center;gap:8px;flex:none;height:32px;padding:0 10px;background:none;border:0;border-bottom:1px solid var(--line,rgba(255,255,255,.07));color:var(--text-2,#a9a9b3);font:500 12px var(--f-body,system-ui,sans-serif);text-align:left;cursor:pointer}',
    '.bwb-temp-h:hover{color:var(--text-1,#e6e6ea)}',
    '.bwb-temp-t{flex:1;min-width:0;white-space:nowrap}',
    '.bwb-temp-c{font-size:10px;color:var(--text-3,#74747f)}',
    '.bwb-temp-body{display:flex;flex-direction:column;min-height:0}',
    '.bwb-temp-body[hidden]{display:none}',
    '.bwb-temp-list{list-style:none;margin:0;padding:6px;display:flex;flex-direction:column;gap:6px;max-height:300px;overflow-y:auto}',
    '.bwb-temp-it{display:flex;align-items:stretch;gap:6px;border:1px solid var(--line-2,rgba(255,255,255,.12));background:rgba(255,255,255,.02);transition:border-color 1.5s ease}',
    '.bwb-temp-it.bwb-temp-hi{border-color:var(--brass,#e2b25c)}',
    '.bwb-temp-open{flex:1;min-width:0;display:flex;flex-direction:column;gap:3px;padding:7px 9px;background:none;border:0;color:var(--text-1,#e6e6ea);font:inherit;text-align:left;cursor:pointer}',
    '.bwb-temp-open:hover .bwb-temp-name{color:var(--brass-2,#f3cf8a)}',
    '.bwb-temp-name{font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.bwb-temp-meta{font:500 10.5px/1.3 var(--f-mono,monospace);color:var(--text-3,#74747f);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.bwb-temp-pin{flex:none;align-self:center;width:28px;height:28px;padding:0;background:transparent;border:1px solid var(--line-2,rgba(255,255,255,.12));color:var(--text-3,#74747f);font:600 13px/1 var(--f-body,system-ui,sans-serif);cursor:pointer}',
    '.bwb-temp-pin:hover{border-color:var(--brass-line,rgba(226,178,92,.42));color:var(--brass-2,#f3cf8a)}',
    '.bwb-temp-pin[aria-pressed="true"]{background:var(--brass,#e2b25c);border-color:var(--brass,#e2b25c);color:var(--ink-0,#111113)}',
    '.bwb-temp-pin:disabled{opacity:.45;cursor:default}',
    '.bwb-temp-err{margin:0;padding:0 10px 8px;font-size:11px;line-height:1.5;color:#f0a0a0;white-space:pre-wrap;word-break:break-word}',
    '.bwb-temp-err[hidden]{display:none}',
    '.bwb-tbox{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px;min-height:26px}',
    '.bwb-tbox[hidden]{display:none}',
    '.bwb-tbox-t{font:500 11px var(--f-mono,monospace);color:var(--text-3,#74747f)}',
    '.bwb-tbox-f{font-size:11px;color:#f0a0a0}',
    '.bwb-tbox-f[hidden]{display:none}',
    '.bwb-room .bwb-kick{padding-right:44px}',
    '.bwb-rset{margin-left:auto;flex:none;height:24px;padding:0 9px;font-size:11.5px;letter-spacing:0;text-transform:none}',
    '.bwb-rset[hidden]{display:none}',
    '.bwb-rp{margin:8px 18px 0;padding:10px;display:flex;flex-direction:column;gap:8px;border:1px solid var(--line-2,rgba(255,255,255,.12));background:rgba(255,255,255,.015)}',
    '.bwb-rp[hidden]{display:none}',
    '.bwb-rp-eff{margin:0;font-size:12px;line-height:1.5;color:var(--text-2,#a9a9b3);word-break:break-word}',
    '.bwb-rp-eff[hidden]{display:none}',
    '.bwb-rp-seg{display:flex;gap:6px}',
    '.bwb-rp-seg[hidden]{display:none}',
    '.bwb-rp-seg .bwb-mode{flex:1}',
    '.bwb-rp-sh{margin:0;font-size:11.5px;line-height:1.5;color:var(--text-3,#74747f)}',
    '.bwb-rp-sh[hidden]{display:none}',
    '.bwb-rp-rows{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}',
    '.bwb-rp-rows[hidden]{display:none}',
    '.bwb-rp-row{display:flex;flex-direction:column;gap:5px;padding:7px 8px;border:1px solid var(--line,rgba(255,255,255,.07));background:rgba(255,255,255,.012)}',
    '.bwb-rp-r{display:flex;gap:6px;align-items:center;min-width:0}',
    '.bwb-rp-r .bwb-inp{flex:1;min-width:0;height:30px;padding:4px 7px}',
    '.bwb-rp-r .bwb-btn{height:30px;flex:none}',
    '.bwb-rp-no{flex:none;min-width:16px;font:500 11px/1 var(--f-mono,monospace);color:var(--text-3,#74747f)}',
    '.bwb-rp-ck{display:flex;gap:5px;align-items:center;margin-right:auto;font-size:11.5px;color:var(--text-2,#a9a9b3);white-space:nowrap}',
    '.bwb-rp-hint{margin:0 0 0 22px;font-size:11.5px;line-height:1.5;color:var(--text-3,#74747f);word-break:break-word;white-space:pre-wrap}',
    '.bwb-rp-hint.bwb-warn{color:var(--warn,#fab219)}',
    '.bwb-rp-foot{display:flex;gap:6px;align-items:center;flex-wrap:wrap}',
    '.bwb-rp-foot[hidden]{display:none}',
    '.bwb-rp-foot .bwb-muted{margin-left:auto}',
    '.bwb-drop{outline:1px dashed var(--brass-line,rgba(226,178,92,.42));outline-offset:2px}',
    '.bwb-fc{position:relative;display:inline-flex;flex-direction:column;gap:2px;max-width:220px;padding:6px 26px 6px 9px;border:1px solid var(--line-2,rgba(255,255,255,.12));background:var(--ink-0,#111113);font-size:12px}',
    '.bwb-fc-n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500;color:var(--text-1,#e6e6ea)}',
    '.bwb-fc-s{color:var(--text-3,#74747f);word-break:break-word}',
    '.bwb-fc-bad{border-color:rgba(208,59,59,.6)}',
    '.bwb-fc-bad .bwb-fc-s{color:#f0a0a0}',
    '.bwb-fc-retry{align-self:flex-start;font:inherit;font-size:11px;padding:0;background:transparent;border:0;color:var(--brass-2,#f3cf8a);cursor:pointer;text-decoration:underline}',
    '.bwb-attc{display:inline-block;max-width:260px;padding:5px 9px;border:1px solid var(--line-2,rgba(255,255,255,.12));background:var(--ink-0,#111113);color:var(--text-1,#e6e6ea);font:500 12px var(--f-body,system-ui,sans-serif);text-align:left;cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.bwb-attc:hover{border-color:var(--brass-line,rgba(226,178,92,.42))}',
    '.bwb-attc:disabled{opacity:.5;cursor:default}',
    '.bwb-attimg{display:flex;flex-direction:column;gap:3px;max-width:220px;text-decoration:none;color:var(--text-2,#a9a9b3)}',
    '.bwb-attn{font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
  ].join('\n');

  var S = {
    ui: null, bot: null, stick: true,
    approvals: new Map(), apprErr: '',
    teams: [], teamByName: new Map(), cardName: new Map(), cardTeam: new Map(), dirAt: 0, dirOk: false,
    selOpen: false, selCard: null, pollTimer: null,
    room: null, rStick: true,
    asm: { sel: { teams: new Set(), cards: new Set() }, open: new Set() },
    attCache: new Map(),
    /* 临时会议室列表（与抽屉标题区共用同一份数据） */
    temp: {
      rooms: [], byId: new Map(), na: false, primed: false, prev: new Set(), hi: new Set(), busy: new Map(),
      flash: '', flashT: null, collapsed: false, sig: '', seq: 0
    }
  };

  /* ---------- 小工具（全部 textContent，不碰 innerHTML） ---------- */
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function btn(text, cls, fn) {
    var b = el('button', cls || 'bwb-btn', text);
    b.type = 'button';
    if (fn) b.addEventListener('click', fn);
    return b;
  }
  function enc(s) { return encodeURIComponent(String(s)); }
  function clip(s, n) { s = s === null || s === undefined ? '' : String(s); return s.length > n ? s.slice(0, n) + ' …（已截断）' : s; }
  function pretty(v) { try { return typeof v === 'string' ? v : JSON.stringify(v, null, 2); } catch (e) { return String(v); } }
  function fmtTime(iso) { var d = iso ? new Date(iso) : null; return d && !isNaN(d.getTime()) ? d.toLocaleString() : ''; }
  function errText(e) {
    var st = e && e.status;
    var msg = e && e.message ? String(e.message) : '';
    var hint = { 400: '参数不合法', 401: '未授权（检查管理员 Key）', 403: '无权限', 404: '不存在或接口未就绪', 409: '状态冲突，当前不可执行', 422: '凭据缺失，Bot 无法启动', 500: '运行时内部错误', 503: '运行时启动失败' }[st];
    if (msg.indexOf('HTTP ') === 0) msg = '';   // 看板 api() 只在错误体不是 {error:{message}} 时给出 "HTTP nnn"，这里不重复
    var head = hint ? hint + (st ? '（HTTP ' + st + '）' : '') : (st ? 'HTTP ' + st : '');
    if (msg && head) return head + '：' + msg;
    return msg || head || '请求失败';
  }
  function isCur(bot) { return !!bot && S.bot === bot; }

  /* ---------- 图片（B1）：待发送缩略图、读成 base64、带鉴权取图（内存缓存） ---------- */
  function pendingOf(kind) {
    if (kind === 'bot') return S.bot ? S.bot.imgs : null;
    return S.room ? S.room.imgs : null;
  }
  function refreshThumbs(kind) {
    if (kind === 'bot') renderBThumbs(); else renderRThumbs();
  }
  function notifyKind(kind, text, k) {
    if (kind === 'bot') notice(text, k); else roomNotice(text, k);
  }
  function revokeList(list) {
    if (!list) return;
    list.forEach(function (it) { if (it.url) URL.revokeObjectURL(it.url); });
    list.length = 0;
  }
  function removeItem(list, it) {
    var i = list.indexOf(it);
    if (i >= 0) list.splice(i, 1);
  }
  function markSending(list, on) { list.forEach(function (x) { x.sending = on; }); }
  function dropSent(list, sent) { sent.forEach(function (it) { removeItem(list, it); }); }
  function readB64(f) {
    return new Promise(function (resolve, reject) {
      var rd = new FileReader();
      rd.onload = function () { var s = String(rd.result || ''); var i = s.indexOf(','); resolve(i >= 0 ? s.slice(i + 1) : ''); };
      rd.onerror = function () { reject(rd.error || new Error('读取失败')); };
      rd.readAsDataURL(f);
    });
  }
  function addPending(kind, files) {
    var list = pendingOf(kind);
    var arr = Array.prototype.slice.call(files || []);
    if (!list || !arr.length) return;
    var msgs = [];
    arr.forEach(function (f) {
      /* 图片照旧走 images 通道（最多 4 张、每张 ≤ 2 MB）；其余文件和超出通道的图片走上传 */
      if (IMG_TYPES.indexOf(f.type) >= 0 && f.size <= IMG_BYTES && list.length < IMG_MAX) {
        var it = { mime: f.type, url: URL.createObjectURL(f), data: '', sending: false };
        list.push(it);
        readB64(f).then(function (b64) { it.data = b64; refreshThumbs(kind); }, function () {
          removeItem(list, it);
          if (it.url) URL.revokeObjectURL(it.url);
          notifyKind(kind, '图片读取失败，已移除。', 'err');
          refreshThumbs(kind);
        });
        return;
      }
      var m = addUpload(kind, f);
      if (m) msgs.push(m);
    });
    refreshThumbs(kind);
    if (msgs.length) notifyKind(kind, msgs.join('\n'), 'warn');
  }
  function removePending(kind, it) {
    var list = pendingOf(kind);
    if (!list || it.sending) return;
    removeItem(list, it);
    if (it.url) URL.revokeObjectURL(it.url);
    refreshThumbs(kind);
  }
  function renderThumbs(box, kind) {
    var imgs = pendingOf(kind) || [];
    var files = pendingFilesOf(kind) || [];
    box.replaceChildren();
    box.hidden = !imgs.length && !files.length;
    imgs.forEach(function (it) {
      var w = el('span', 'bwb-th');
      var im = el('img');
      im.src = it.url; im.alt = '待发送的图片';
      var x = btn('×', 'bwb-th-x', function () { removePending(kind, it); });
      x.setAttribute('aria-label', '移除这张图片');
      x.disabled = !!it.sending;
      w.append(im, x);
      box.append(w);
    });
    files.forEach(function (it) { box.append(fileCard(kind, it)); });
    syncSend(kind);
  }
  function renderBThumbs() { renderThumbs(buildUI().bThumbs, 'bot'); }
  function renderRThumbs() { renderThumbs(buildUI().rThumbs, 'room'); }

  /* ---------- 文件附件：非图片、超出图片通道的图片 → POST /api/bot-runtime/uploads；文本末尾插 [附件 名](upload://id) ---------- */
  function pendingFilesOf(kind) {
    var o = kind === 'bot' ? S.bot : S.room;
    if (!o) return null;
    if (!o.files) o.files = [];
    return o.files;
  }
  function isInFiles(kind, it) { var l = pendingFilesOf(kind); return !!l && l.indexOf(it) >= 0; }
  /* 显示名净化：] ( ) 与换行换成空格，最长 160 个 UTF-16 码元 */
  function attClean(name) {
    var s = String(name || '').replace(/[\]()\r\n\u2028\u2029]/g, ' ').replace(/\s+/g, ' ').trim();
    var out = '', n = 0;
    Array.from(s).forEach(function (ch) { if (n + ch.length <= 160) { out += ch; n += ch.length; } });
    return out || '附件';
  }
  function attMarker(name, id) { return '[附件 ' + attClean(name) + '](upload://' + id + ')'; }
  /* 发送时把已上传文件的标记追加到文末，各占一行；没有文件时原样返回 */
  function withAtts(text, items) {
    if (!items.length) return text;
    var marks = items.map(function (x) { return attMarker(x.name, x.id); }).join('\n');
    var body = String(text || '').replace(/\s+$/, '');
    return body ? body + '\n' + marks : marks;
  }
  /* 把正文里的附件标记拿出来：返回去掉标记的正文和标记列表；畸形编号不识别 */
  function splitAtts(text) {
    var src = String(text || ''), re = new RegExp(ATT_SRC, 'g'), atts = [], out = '', last = 0, m;
    while ((m = re.exec(src)) !== null) { out += src.slice(last, m.index); atts.push({ name: m[1], id: m[2] }); last = re.lastIndex; }
    if (!atts.length) return { text: src, atts: atts };
    out += src.slice(last);
    return { text: out.replace(/\n{3,}/g, '\n\n').replace(/^\s+|\s+$/g, ''), atts: atts };
  }
  function fmtSize(n) {
    n = Number(n) || 0;
    if (n < 1024) return Math.round(n) + ' B';
    if (n < 1048576) return Math.round(n / 102.4) / 10 + ' KB';
    return Math.round(n / 104857.6) / 10 + ' MB';
  }
  function addUpload(kind, f) {
    var files = pendingFilesOf(kind);
    if (!files) return '';
    var name = f.name || '文件';
    if (files.length >= UP_MAX) return '每条消息最多 ' + UP_MAX + ' 个文件，多余的未添加。';
    if (f.size > UP_BYTES) return '“' + name + '”超过 20 MB，未上传。';
    var it = { name: name, size: f.size, mime: f.type || 'application/octet-stream', file: f, id: '', state: 'uploading', err: '', sending: false };
    files.push(it);
    doUpload(kind, it);
    return '';
  }
  async function doUpload(kind, it) {
    it.state = 'uploading'; it.err = '';
    refreshThumbs(kind);
    try {
      var data = await readB64(it.file);
      var out = await rt('/uploads', { method: 'POST', body: { name: it.name, mime: it.mime, data: data } });
      var id = out && typeof out === 'object' && out.id !== undefined ? String(out.id) : '';
      if (!/^up_[0-9a-f]{16}$/.test(id)) throw new Error('上传返回的编号不合法');
      if (!isInFiles(kind, it)) return;   // 上传途中已被移除
      it.id = id; it.state = 'done'; it.file = null;
    } catch (e) {
      if (!isInFiles(kind, it)) return;
      it.state = 'error'; it.err = '上传失败：' + errText(e);
    }
    refreshThumbs(kind);
  }
  function removeFile(kind, it) {
    var list = pendingFilesOf(kind);
    if (!list || it.sending) return;
    removeItem(list, it);
    refreshThumbs(kind);
  }
  function fileCard(kind, it) {
    var c = el('span', 'bwb-fc' + (it.state === 'error' ? ' bwb-fc-bad' : ''));
    var sub = it.state === 'uploading' ? '上传中… ' + fmtSize(it.size) : it.state === 'error' ? it.err : fmtSize(it.size);
    c.append(el('b', 'bwb-fc-n', it.name), el('small', 'bwb-fc-s', sub));
    if (it.state === 'error' && it.file) c.append(btn('重试', 'bwb-fc-retry', function () { doUpload(kind, it); }));
    var x = btn('×', 'bwb-th-x', function () { removeFile(kind, it); });
    x.setAttribute('aria-label', '移除这个附件');
    x.disabled = !!it.sending;
    c.append(x);
    return c;
  }
  /* 发送钮：发送中或有附件仍在上传时禁用 */
  function syncSend(kind) {
    var ui = buildUI();
    var o = kind === 'bot' ? S.bot : S.room;
    var up = !!o && (o.files || []).some(function (f) { return f.state === 'uploading'; });
    var b = kind === 'bot' ? ui.send : ui.roomSend;
    b.disabled = !!(o && o.sending) || up;
    b.title = up ? '附件上传中' : '';
  }
  function anyFileInput(kind) {
    var f = el('input');
    f.type = 'file'; f.multiple = true; f.hidden = true;
    f.addEventListener('change', function () { addPending(kind, f.files); f.value = ''; });
    return f;
  }
  /* 取上传文件：带鉴权 GET，返回 Blob；错误带 status */
  function authGet(path) {
    var headers = {};
    var k = typeof authKey === 'function' ? authKey() : null;
    if (k) headers.Authorization = 'Bearer ' + k;
    var base = typeof API_BASE === 'string' ? API_BASE : '';
    return fetch(base + RT + path, { headers: headers }).then(function (res) {
      if (!res.ok) { var e = new Error('HTTP ' + res.status); e.status = res.status; throw e; }
      return res.blob();
    });
  }
  function uploadUrl(id) {
    var key = 'up:' + id;
    if (!S.attCache.has(key)) {
      var p = authGet('/uploads/' + enc(id)).then(function (b) { return URL.createObjectURL(b); });
      p.catch(function () { S.attCache.delete(key); });
      S.attCache.set(key, p);
    }
    return S.attCache.get(key);
  }
  /* 消息里的附件卡：图片是缩略图（点开看大图），其它文件是下载按钮 */
  function attsRow(atts) {
    var row = el('div', 'bwb-atts');
    atts.forEach(function (a) { row.append(attCard(a)); });
    return row;
  }
  function attCard(a) {
    if (IMG_EXT_RE.test(a.name)) {
      var l = el('a', 'bwb-attl bwb-attimg');
      l.target = '_blank'; l.rel = 'noopener'; l.title = a.name;
      var im = el('img', 'bwb-att');
      im.alt = a.name; im.loading = 'lazy';
      l.append(im, el('small', 'bwb-attn', a.name));
      uploadUrl(a.id).then(function (u) { im.src = u; l.href = u; }, function () {
        l.replaceChildren(el('span', 'bwb-muted', '📎 ' + a.name + '（图片加载失败）'));
      });
      return l;
    }
    var b = btn('📎 ' + a.name, 'bwb-attc', function () { downloadUpload(a, b); });
    b.title = '下载 ' + a.name;
    return b;
  }
  async function downloadUpload(a, b) {
    b.disabled = true;
    try {
      var blob = await authGet('/uploads/' + enc(a.id));
      var url = URL.createObjectURL(blob);
      var link = document.createElement('a');
      link.href = url; link.download = a.name;
      document.body.append(link); link.click(); link.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
    } catch (e) {
      b.textContent = '📎 ' + a.name + '（下载失败：' + errText(e) + '）';
    } finally { b.disabled = false; }
  }
  function imgFileInput(kind) {
    var f = el('input');
    f.type = 'file'; f.accept = IMG_ACCEPT; f.multiple = true; f.hidden = true;
    f.addEventListener('change', function () { addPending(kind, f.files); f.value = ''; });
    return f;
  }
  function hasFiles(ev) {
    var t = ev.dataTransfer && ev.dataTransfer.types;
    return !!t && Array.prototype.indexOf.call(t, 'Files') >= 0;
  }

  function onDropImg(kind, ev) {
    if (!hasFiles(ev)) return;
    ev.preventDefault();
    addPending(kind, ev.dataTransfer.files);
  }
  function onPasteImg(kind, ev) {
    var cd = ev.clipboardData;
    var items = cd && cd.items ? cd.items : [];
    var files = [], hasText = false, anyImg = false;
    for (var i = 0; i < items.length; i++) {
      if (items[i].kind === 'string' && items[i].type === 'text/plain') hasText = true;
      if (items[i].kind === 'file') {
        var f = items[i].getAsFile();
        if (f) { files.push(f); if (IMG_TYPES.indexOf(f.type) >= 0) anyImg = true; }
      }
    }
    if (!files.length) return;
    /* 只有图或只有文件的粘贴不把它当文字（文件名不进输入框）；图加文字的粘贴照常粘文字 */
    if (!hasText || !anyImg) ev.preventDefault();
    addPending(kind, files);
  }
  /* 拖入文件时输入区加一条细边框；离开或放下时去掉。页面其它地方不处理 */
  function dropHi(zone, on) { zone.classList.toggle('bwb-drop', !!on); }
  function bindDropZone(zone, kind) {
    zone.addEventListener('dragover', function (ev) { if (hasFiles(ev)) { ev.preventDefault(); dropHi(zone, true); } });
    zone.addEventListener('dragleave', function (ev) { if (!zone.contains(ev.relatedTarget)) dropHi(zone, false); });
    zone.addEventListener('drop', function (ev) { dropHi(zone, false); onDropImg(kind, ev); });
  }
  /* 取图：与 SSE 相同的 Bearer 拉 /attachments/:id，转 blob URL；按 id 缓存，避免重复取 */
  function attachmentUrl(id) {
    var key = String(id);
    if (!S.attCache.has(key)) {
      var p = (async function () {
        var headers = {};
        var k = typeof authKey === 'function' ? authKey() : null;
        if (k) headers.Authorization = 'Bearer ' + k;
        var base = typeof API_BASE === 'string' ? API_BASE : '';
        var res = await fetch(base + RT + '/attachments/' + enc(key), { headers: headers });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return URL.createObjectURL(await res.blob());
      })();
      p.catch(function () { S.attCache.delete(key); });
      S.attCache.set(key, p);
    }
    return S.attCache.get(key);
  }
  /* 消息气泡里的图：远端图（{id,mime}）经鉴权取图；本地图（待发送那份）直接用已有的 blob URL */
  function imgRow(node, items) {
    var row = el('div', 'bwb-atts');
    items.forEach(function (it) {
      if (!it || it.id === undefined || it.id === null) return;
      var a = el('a', 'bwb-attl');
      a.target = '_blank'; a.rel = 'noopener';
      var im = el('img', 'bwb-att');
      im.alt = '图片'; im.loading = 'lazy';
      a.append(im);
      row.append(a);
      attachmentUrl(it.id).then(function (u) { im.src = u; a.href = u; }, function () {
        a.replaceChildren(el('span', 'bwb-muted', '[图片加载失败]'));
      });
    });
    node.append(row);
  }
  function localImgRow(node, list) {
    var row = el('div', 'bwb-atts');
    list.forEach(function (it) {
      var a = el('a', 'bwb-attl');
      a.href = it.url; a.target = '_blank'; a.rel = 'noopener';
      var im = el('img', 'bwb-att');
      im.src = it.url; im.alt = '图片';
      a.append(im);
      row.append(a);
    });
    node.append(row);
  }

  /* 看板 api() 原样透传；运行时信封 {ok,data}/{ok:false,error,code} 在这里拆开 */
  function gw(path, opt) {
    if (typeof api !== 'function') return Promise.reject(new Error('看板 api() 不可用'));
    return api(path, opt || {});
  }
  async function rt(path, opt) {
    var r = await gw(RT + path, opt);
    if (r && typeof r === 'object' && 'ok' in r) {
      if (r.ok === false) {
        var e = new Error(typeof r.error === 'string' ? r.error : (r.error && r.error.message) || '请求失败');
        e.code = r.code || (r.error && r.error.code) || null;
        throw e;
      }
      return r.data;
    }
    return r;
  }

  /* ---------- 团队与身份卡名称（复用 bot-cluster 同源接口：/api/teams、/api/teams/:id/identity-cards） ---------- */
  async function loadDirectory(force) {
    if (!force && S.dirOk && Date.now() - S.dirAt < DIR_TTL_MS) return;
    var t = await gw('/api/teams');
    var list = t && Array.isArray(t.teams) ? t.teams : [];
    var teams = [];
    list.forEach(function (x) { if (x && x.id !== null && x.id !== undefined) teams.push({ id: String(x.id), name: String(x.name !== undefined && x.name !== null ? x.name : x.id) }); });
    var names = new Map(), team = new Map();
    for (var i = 0; i < teams.length; i++) {
      var tid = teams[i].id;
      try {
        var cards = await gw('/api/teams/' + enc(tid) + '/identity-cards');
        (Array.isArray(cards) ? cards : []).forEach(function (c) {
          if (c && c.id !== null && c.id !== undefined) { names.set(String(c.id), String(c.name !== undefined && c.name !== null ? c.name : c.id)); team.set(String(c.id), tid); }
        });
      } catch (e) { /* 单个团队读取失败不影响其它团队 */ }
    }
    S.teams = teams;
    S.teamByName = new Map(teams.map(function (x) { return [x.name, x.id]; }));
    S.cardName = names; S.cardTeam = team;
    S.dirAt = Date.now(); S.dirOk = true;
  }
  function nameOf(card) {
    if (S.cardName.has(card)) return S.cardName.get(card);
    if (S.bot && S.bot.card === card) return S.bot.name;
    return card;
  }

  /* ---------- UI 构建（一次性） ---------- */
  function injectStyle() {
    if (document.getElementById('bwbStyle')) return;
    var s = el('style');
    s.id = 'bwbStyle';
    s.textContent = CSS;
    (document.head || document.documentElement).append(s);
  }
  function field(labelText, control, hint) {
    var w = el('label', 'bwb-field');
    w.append(el('span', 'bwb-lbl', labelText), control);
    if (hint) w.append(el('small', 'bwb-muted', hint));
    return w;
  }
  function buildUI() {
    if (S.ui) return S.ui;
    injectStyle();
    var ui = { panes: {}, tabBtns: {} };
    var root = el('div'); root.id = 'bwbRoot';
    ui.root = root;

    /* Bot 抽屉 */
    var d = el('aside', 'bwb-drawer'); d.hidden = true; d.setAttribute('aria-label', 'Bot 工作台');
    var head = el('header', 'bwb-head');
    var kick = el('div', 'bwb-kick');
    ui.kickId = el('span', 'bwb-id');
    kick.append(el('span', null, 'BOT WORKBENCH'), ui.kickId);
    ui.title = el('h2', 'bwb-title');
    ui.pill = el('span', 'bwb-pill', STATE_LABEL.LOADING);
    ui.pill.dataset.s = 'LOADING';
    ui.closeBot = btn('×', 'bwb-x', closeBotDrawer);
    ui.closeBot.setAttribute('aria-label', '关闭 Bot 工作台');
    ui.teamBtn = btn('团队群聊', 'bwb-btn bwb-teambtn', openBotTeamRoom);
    head.append(kick, ui.title, ui.teamBtn, ui.pill, ui.closeBot);

    var tabs = el('nav', 'bwb-tabs'); tabs.setAttribute('role', 'tablist');
    [['chat', '对话'], ['settings', '设置'], ['knowledge', '知识库'], ['tasks', '任务']].forEach(function (p) {
      var b = btn(p[1], 'bwb-tab', function () { showPane(p[0]); });
      b.setAttribute('role', 'tab'); b.dataset.pane = p[0];
      ui.tabBtns[p[0]] = b; tabs.append(b);
    });
    ui.notice = el('div', 'bwb-notice'); ui.notice.setAttribute('role', 'status'); ui.notice.hidden = true;

    /* 对话页 */
    var pChat = el('section', 'bwb-pane'); pChat.dataset.pane = 'chat';
    ui.hist = el('span', 'bwb-muted', '');
    ui.interrupt = btn('中断当前回合', 'bwb-btn bwb-danger', interruptBot);
    ui.interrupt.disabled = true;
    var bar = el('div', 'bwb-bar'); bar.append(ui.hist, ui.interrupt);
    ui.log = el('div', 'bwb-log');
    ui.log.setAttribute('role', 'log'); ui.log.setAttribute('aria-live', 'polite');
    ui.log.addEventListener('scroll', function () { S.stick = ui.log.scrollHeight - ui.log.scrollTop - ui.log.clientHeight < 80; });
    var comp = el('div', 'bwb-comp');
    ui.input = el('textarea', 'bwb-inp'); ui.input.rows = 2; ui.input.placeholder = '发给这个 Bot（回车发送，Shift + 回车换行）';
    ui.input.addEventListener('keydown', function (ev) {
      if (slashKey('bot', ev)) return;
      // 回车发送；Shift + 回车换行；输入法选字时的回车不算
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); sendMsg(); }
    });
    ui.input.addEventListener('paste', function (ev) { onPasteImg('bot', ev); });
    ui.input.addEventListener('input', function () { onSlashInput('bot'); });
    ui.input.addEventListener('blur', function () { setTimeout(function () { hideSlash('bot'); }, 150); });
    ui.botPop = el('ul', 'bwb-mention bwb-slash'); ui.botPop.setAttribute('role', 'listbox'); ui.botPop.hidden = true;
    comp.style.position = 'relative';
    comp.append(ui.botPop);
    ui.bFile = imgFileInput('bot');
    ui.bImg = btn('图片', 'bwb-btn', function () { ui.bFile.click(); });
    ui.bImg.title = '选择图片（png / jpeg / webp / gif，最多 4 张，每张 ≤ 2 MB；超出的图片作为文件上传）';
    ui.bFilePick = anyFileInput('bot');
    ui.bAtt = btn('文件', 'bwb-btn', function () { ui.bFilePick.click(); });
    ui.bAtt.title = '选择任意文件（可多选，每个 ≤ 20 MB，每条消息最多 10 个）';
    ui.send = btn('发送', 'bwb-btn bwb-primary', sendMsg);
    ui.bThumbs = el('div', 'bwb-thumbs'); ui.bThumbs.hidden = true;
    ui.bPlus = btn('＋', 'bwb-btn bwb-plus', function () { toggleSkillPanel('bot'); });
    ui.bPlus.title = '技能：搜索并插入 /技能名';
    ui.bSkp = skillPanel('bot');
    comp.append(ui.bPlus, ui.input, ui.bImg, ui.bAtt, ui.send, ui.bFile, ui.bFilePick, ui.bSkp);
    bindDropZone(comp, 'bot');
    pChat.append(bar, ui.log, ui.bThumbs, comp);
    ui.panes.chat = pChat;

    /* 设置页 */
    var pSet = el('section', 'bwb-pane'); pSet.dataset.pane = 'settings'; pSet.hidden = true;
    var sf = el('form', 'bwb-form');
    sf.addEventListener('submit', saveSettings);
    ui.setForm = sf;
    ui.setNote = el('p', 'bwb-note');
    /* 名称、团队、常驻在网关 R2 中只读/未开放：不加 .bwb-w，始终禁用 */
    ui.fName = el('input', 'bwb-inp'); ui.fName.type = 'text'; ui.fName.readOnly = true; ui.fName.disabled = true;
    ui.fTeam = el('input', 'bwb-inp'); ui.fTeam.type = 'text'; ui.fTeam.readOnly = true; ui.fTeam.disabled = true;
    ui.fPreset = el('textarea', 'bwb-inp bwb-ta bwb-w');
    ui.fPreset.placeholder = '岗位说明（系统提示）：多行，保存后下一条消息生效';
    ui.fModel = el('input', 'bwb-inp bwb-w'); ui.fModel.type = 'text'; ui.fModel.setAttribute('list', 'bwbModels');
    ui.fModel.placeholder = '模型名（可输入，下方为常用候选）';
    var fs = el('fieldset');
    fs.append(el('legend', null, '工具权限档位'));
    ui.toolRadios = [];
    TOOL_PROFILES.forEach(function (p) {
      var lab = el('label', 'bwb-radio');
      var r = el('input', 'bwb-w'); r.type = 'radio'; r.name = 'bwbTool'; r.value = p.v;
      lab.append(r, el('span', null, p.t));
      fs.append(lab); ui.toolRadios.push(r);
    });
    ui.fResident = el('input'); ui.fResident.type = 'checkbox'; ui.fResident.disabled = true;
    var resLab = el('label', 'bwb-check');
    resLab.append(ui.fResident, el('span', null, '常驻：网关尚未开放，固定为关（用到才启动，闲置回收）'));
    var sbtn = btn('保存设置', 'bwb-btn bwb-primary bwb-w', null); sbtn.type = 'submit';
    sf.append(
      field('名称（只读，在网关身份卡中修改）', ui.fName),
      field('所属团队（只读）', ui.fTeam),
      field('预设（岗位说明）', ui.fPreset),
      field('模型', ui.fModel, '常用候选：' + MODELS.join(' / ')),
      fs, resLab, sbtn
    );
    var modelsList = el('datalist'); modelsList.id = 'bwbModels';
    MODELS.forEach(function (m) { var o = el('option'); o.value = m; modelsList.append(o); });
    pSet.append(ui.setNote, sf, modelsList);
    ui.panes.settings = pSet;

    /* 知识库页 */
    var pKb = el('section', 'bwb-pane'); pKb.dataset.pane = 'knowledge'; pKb.hidden = true;
    var kbBar = el('div', 'bwb-bar');
    ui.kbQ = el('input', 'bwb-inp'); ui.kbQ.type = 'search'; ui.kbQ.placeholder = '搜索这个 Bot 的记忆卡片';
    ui.kbQ.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); loadKnowledge(); } });
    ui.kbQ.style.flex = '1';
    kbBar.append(ui.kbQ, btn('搜索', 'bwb-btn', function () { loadKnowledge(); }), btn('新增', 'bwb-btn bwb-primary', function () { openKbEditor(null); }));
    ui.kbNote = el('p', 'bwb-note');
    ui.kbEd = el('div', 'bwb-ed'); ui.kbEd.hidden = true;
    ui.kbEdHead = el('b', null, '');
    ui.kbEdTitle = el('input', 'bwb-inp'); ui.kbEdTitle.type = 'text'; ui.kbEdTitle.placeholder = '标题（必填，最多 60 字）';
    ui.kbEdBody = el('textarea', 'bwb-inp bwb-ta'); ui.kbEdBody.placeholder = '记忆内容';
    ui.kbEdSave = btn('保存', 'bwb-btn bwb-primary', saveKb);
    ui.kbEdId = null;
    ui.kbEd.append(ui.kbEdHead, ui.kbEdTitle, ui.kbEdBody, el('div', 'bwb-acts', null));
    ui.kbEd.lastChild.append(btn('取消', 'bwb-btn', function () { ui.kbEd.hidden = true; }), ui.kbEdSave);
    ui.kbList = el('ul', 'bwb-list');
    pKb.append(kbBar, ui.kbNote, ui.kbEd, ui.kbList);
    ui.panes.knowledge = pKb;

    /* 任务页：看板 /api/bot-tasks 中指派给本 Bot 的任务；「交给它执行」= POST .../tasks/:id/run */
    var pTask = el('section', 'bwb-pane'); pTask.dataset.pane = 'tasks'; pTask.hidden = true;
    var tBar = el('div', 'bwb-bar');
    ui.taskNote = el('span', 'bwb-muted', '');
    tBar.append(ui.taskNote, btn('刷新', 'bwb-btn', function () { loadTasks(); }));
    ui.taskList = el('ul', 'bwb-list');
    pTask.append(
      tBar,
      el('p', 'bwb-note', '列表来自看板（只读）。「交给它执行」会让 Bot 开始干活；完成后任务进入「待审核」，由你在看板任务卡上确认完成，本页不写「已完成」。'),
      ui.taskList
    );
    ui.panes.tasks = pTask;

    d.append(head, tabs, ui.notice, pChat, pSet, pKb, pTask);
    ui.drawer = d;

    /* 团队群聊抽屉 */
    var r = el('aside', 'bwb-drawer bwb-room'); r.hidden = true; r.setAttribute('aria-label', '团队群聊');
    var rh = el('header', 'bwb-head');
    ui.roomTitle = el('h2', 'bwb-title', '');
    ui.roomBack = btn('← 返回 Bot', 'bwb-btn bwb-teambtn', backToBot); ui.roomBack.hidden = true;
    var rx = btn('×', 'bwb-x', closeRoom); rx.setAttribute('aria-label', '关闭群聊');
    /* 临时会议室的保留按钮与剩余时间（标题下一行；只有临时会议室才显示） */
    ui.roomTempBox = el('div', 'bwb-tbox'); ui.roomTempBox.hidden = true;
    ui.roomTempLeft = el('span', 'bwb-tbox-t', '');
    ui.roomPin = el('button', 'bwb-temp-pin', '✓'); ui.roomPin.type = 'button';
    ui.roomPin.addEventListener('click', function () { if (S.room && S.room.id !== null && S.room.id !== undefined) togglePin(S.room.id); });
    ui.roomTempFlash = el('span', 'bwb-tbox-f', ''); ui.roomTempFlash.hidden = true;
    ui.roomTempBox.append(ui.roomPin, ui.roomTempLeft, ui.roomTempFlash);
    /* 团队模型路由的「设置」按钮：只在团队群聊显示（openRoomView 决定），放在 GROUP CHAT 行右侧 */
    var rkick = el('div', 'bwb-kick', 'GROUP CHAT');
    ui.roomRouteBtn = btn('设置', 'bwb-btn bwb-rset', toggleRoutePanel);
    ui.roomRouteBtn.title = '团队模型路由：决定这个团队的 Bot 用哪条通道、哪个模型';
    ui.roomRouteBtn.setAttribute('aria-expanded', 'false');
    ui.roomRouteBtn.hidden = true;
    rkick.append(ui.roomRouteBtn);
    rh.append(rkick, ui.roomTitle, ui.roomTempBox, ui.roomBack, rx);
    ui.roomMeta = el('p', 'bwb-note', '');
    ui.roomMembers = el('div', 'bwb-members');
    ui.roomNotice = el('div', 'bwb-notice'); ui.roomNotice.setAttribute('role', 'status'); ui.roomNotice.hidden = true;
    ui.roomMore = btn('加载更早消息', 'bwb-btn bwb-more', loadOlderMessages); ui.roomMore.hidden = true;
    ui.roomLog = el('div', 'bwb-log bwb-rlog');
    ui.roomLog.setAttribute('role', 'log'); ui.roomLog.setAttribute('aria-live', 'polite');
    ui.roomLog.addEventListener('scroll', function () { S.rStick = ui.roomLog.scrollHeight - ui.roomLog.scrollTop - ui.roomLog.clientHeight < 80; });
    ui.roomTyping = el('div', 'bwb-typing', '');
    ui.roomPop = el('ul', 'bwb-mention'); ui.roomPop.setAttribute('role', 'listbox'); ui.roomPop.hidden = true;
    ui.roomInput = el('textarea', 'bwb-inp');
    ui.roomInput.rows = 2;
    ui.roomInput.placeholder = '回车发送：不 @ 所有人都回，@ 谁只有谁回；输入 /stop 停止所有 Bot';
    ui.roomInput.addEventListener('input', onRoomInput);
    ui.roomInput.addEventListener('keydown', onRoomKey);
    ui.roomInput.addEventListener('paste', function (ev) { onPasteImg('room', ev); });
    ui.roomSend = btn('发送', 'bwb-btn bwb-primary', sendRoomMsg);
    ui.rFile = imgFileInput('room');
    ui.roomImg = btn('图片', 'bwb-btn', function () { ui.rFile.click(); });
    ui.roomImg.title = '选择图片（png / jpeg / webp / gif，最多 4 张，每张 ≤ 2 MB；超出的图片作为文件上传）';
    ui.rFilePick = anyFileInput('room');
    ui.roomAtt = btn('文件', 'bwb-btn', function () { ui.rFilePick.click(); });
    ui.roomAtt.title = '选择任意文件（可多选，每个 ≤ 20 MB，每条消息最多 10 个）';
    ui.rThumbs = el('div', 'bwb-thumbs bwb-rthumbs'); ui.rThumbs.hidden = true;
    var rcomp = el('div', 'bwb-rcol');
    ui.rPlus = btn('＋', 'bwb-btn bwb-plus', function () { toggleSkillPanel('room'); });
    ui.rPlus.title = '技能：搜索并插入 /技能名';
    ui.rSkp = skillPanel('room');
    rcomp.append(ui.roomPop, ui.rPlus, ui.roomInput, ui.roomImg, ui.roomAtt, ui.roomSend, ui.rFile, ui.rFilePick, ui.rSkp);
    bindDropZone(rcomp, 'room');
    /* 模式切换（B2）：成员条下面一排 对话 / 计划 / 目标，当前模式高亮 */
    var modeRow = el('div', 'bwb-modes');
    modeRow.setAttribute('role', 'group'); modeRow.setAttribute('aria-label', '群聊模式');
    ui.modeBtns = ['chat', 'plan', 'goal'].map(function (m) {
      var mb = btn(MODE_LABEL[m], 'bwb-mode', function () { setMode(m); });
      mb.dataset.mode = m;
      mb.setAttribute('aria-pressed', 'false');
      modeRow.append(mb);
      return mb;
    });
    /* 长任务看板（B2）：折叠区；有计划时展开，没有计划只显示一行「还没有长任务」 */
    var planBox = el('details', 'bwb-plan');
    ui.planBox = planBox;
    ui.planSum = el('summary', 'bwb-plan-s', '长任务看板');
    ui.planBody = el('div', 'bwb-plan-body');
    planBox.append(ui.planSum, ui.planBody);
    ui.reworkBox = el('div', 'bwb-rw');
    ui.reworkInput = el('textarea', 'bwb-inp'); ui.reworkInput.rows = 3;
    ui.reworkInput.placeholder = '返工说明（必填）：哪里不对、要补什么';
    ui.reworkGo = btn('提交返工', 'bwb-btn bwb-primary', submitRework);
    ui.reworkBox.append(el('span', 'bwb-lbl', '打回返工说明'), ui.reworkInput, el('div', 'bwb-acts', null));
    ui.reworkBox.lastChild.append(btn('收起', 'bwb-btn', function () { toggleRework(false); }), ui.reworkGo);
    /* 团队模型路由面板：在模式按钮行下方；默认收起，展开才拉数据；草稿（rp.draft）与已保存值（rp.base）分开 */
    var rpn = el('section', 'bwb-rp'); rpn.hidden = true; rpn.setAttribute('aria-label', '团队模型路由');
    ui.rpEff = el('p', 'bwb-rp-eff', '');
    ui.rpNote = el('p', 'bwb-note', ''); ui.rpNote.hidden = true;
    ui.rpStratBox = el('div', 'bwb-rp-seg');
    ui.rpStratBox.setAttribute('role', 'group'); ui.rpStratBox.setAttribute('aria-label', '路由策略');
    ui.rpStratBtns = RP_STRATS.map(function (s) {
      var sb = btn(s.t, 'bwb-mode', function () { rpSetStrat(s.v); });
      sb.dataset.v = s.v; sb.setAttribute('aria-pressed', 'false');
      ui.rpStratBox.append(sb);
      return sb;
    });
    ui.rpStratHint = el('p', 'bwb-rp-sh', '');
    ui.rpRows = el('ol', 'bwb-rp-rows');
    ui.rpFoot = el('div', 'bwb-rp-foot');
    ui.rpAdd = btn('＋ 添加一条', 'bwb-btn', rpAddRow);
    ui.rpSave = btn('保存', 'bwb-btn', rpSave);
    ui.rpRestore = btn('还原', 'bwb-btn', rpRestore);
    ui.rpDirty = el('span', 'bwb-muted', '有未保存的更改');
    ui.rpFoot.append(ui.rpAdd, ui.rpSave, ui.rpRestore, ui.rpDirty);
    rpn.append(el('span', 'bwb-lbl', '团队模型路由'), ui.rpEff, ui.rpNote, ui.rpStratBox, ui.rpStratHint, ui.rpRows, ui.rpFoot);
    ui.rPanel = rpn;
    r.append(rh, ui.roomMeta, ui.roomMembers, modeRow, rpn, ui.roomNotice, planBox, ui.roomMore, ui.roomLog, ui.roomTyping, ui.rThumbs, rcomp);
    ui.room = r;

    /* 右下角：待审批面板 + 恢复入口 + 角标（全局，点开才出现） */
    var dock = el('div', 'bwb-dock');
    var ap = el('section', 'bwb-appr'); ap.hidden = true; ap.setAttribute('aria-label', '待审批');
    var aph = el('div', 'bwb-appr-h');
    ui.apprTitle = el('b', null, '待审批');
    aph.append(ui.apprTitle, btn('刷新', 'bwb-btn', function () { refreshApprovals(); }), btn('×', 'bwb-x', toggleAppr));
    ui.apprNote = el('p', 'bwb-note', '');
    ui.apprList = el('ul', 'bwb-apl');
    ap.append(aph, ui.apprNote, ui.apprList);
    ui.appr = ap;
    ui.reopen = btn('打开 Bot 工作台', 'bwb-pill2', reopenBot); ui.reopen.hidden = true;
    ui.badge = btn('待审批 0', 'bwb-badge', toggleAppr);
    ui.badge.setAttribute('aria-expanded', 'false');
    /* 项目大会（B1）：右下角按钮点开才出现的面板；上半已有大会，下半新建（团队整队勾选 / 成员单选，上限 50） */
    var asmP = el('section', 'bwb-appr bwb-asm'); asmP.hidden = true; asmP.setAttribute('aria-label', '项目大会');
    var asmH = el('div', 'bwb-appr-h');
    asmH.append(el('b', null, '项目大会'), btn('刷新', 'bwb-btn', function () { refreshAsm(); }), btn('×', 'bwb-x', function () { closeAsm(); }));
    ui.asmRoomsNote = el('p', 'bwb-note', '');
    ui.asmRooms = el('ul', 'bwb-apl');
    ui.asmName = el('input', 'bwb-inp'); ui.asmName.type = 'text'; ui.asmName.maxLength = 40; ui.asmName.placeholder = '会议名（必填，最多 40 字）';
    ui.asmTeams = el('ul', 'bwb-apl');
    ui.asmCount = el('span', 'bwb-muted', '已选 0 人（上限 ' + ASM_MAX + '）');
    ui.asmGo = btn('开会', 'bwb-btn bwb-primary', createAsm); ui.asmGo.disabled = true;
    ui.asmNote = el('p', 'bwb-note', '');
    var asmActs = el('div', 'bwb-acts'); asmActs.append(ui.asmCount, ui.asmGo);
    ui.asmHead = asmH.firstChild;
    ui.asmRecLbl = el('div', 'bwb-lbl', '大会记录（点进去能看到全部历史对话，并接着聊）');
    ui.asmNewLbl = el('div', 'bwb-lbl', '新建项目大会（团队整队勾选，或展开后单独勾成员）');
    ui.asmNewParts = [ui.asmNewLbl, ui.asmName, ui.asmTeams, asmActs, ui.asmNote];
    ui.asmRecParts = [ui.asmRecLbl, ui.asmRoomsNote, ui.asmRooms];
    asmP.append(asmH, ui.asmRecLbl, ui.asmRoomsNote, ui.asmRooms, ui.asmNewLbl, ui.asmName, ui.asmTeams, asmActs, ui.asmNote);
    ui.asmP = asmP;
    ui.asmBtn = btn('项目大会', 'bwb-badge', function () { toggleAsm('new'); });
    ui.asmBtn.setAttribute('aria-expanded', 'false');
    ui.asmRecBtn = btn('大会记录', 'bwb-badge', function () { toggleAsm('rec'); });
    ui.asmTmpBtn = btn('临时讨论', 'bwb-badge', function () { toggleAsm('tmp'); });
    ui.asmTmpBtn.setAttribute('aria-expanded', 'false');
    ui.asmRecBtn.setAttribute('aria-expanded', 'false');
    var dockRow = el('div', 'bwb-dockrow');
    dockRow.append(ui.asmRecBtn, ui.asmTmpBtn, ui.asmBtn, ui.badge);
    dock.append(ap, asmP, ui.reopen, dockRow);

    /* 临时会议室列表：左下角，只在 Bot 集群页面显示；没有临时会议室时整块隐藏；折叠状态记 localStorage */
    var tmp = el('section', 'bwb-temp'); tmp.hidden = true; tmp.setAttribute('aria-label', '临时会议室');
    ui.tempHead = btn(null, 'bwb-temp-h', function () { toggleTempCollapsed(); });
    ui.tempHead.setAttribute('aria-controls', 'bwbTempBody');
    ui.tempCount = el('span', 'bwb-temp-t', '临时会议室 0');
    ui.tempArrow = el('span', 'bwb-temp-c', '▾');
    ui.tempHead.append(ui.tempCount, ui.tempArrow);
    ui.tempBody = el('div', 'bwb-temp-body'); ui.tempBody.id = 'bwbTempBody';
    ui.tempUl = el('ul', 'bwb-temp-list');
    ui.tempErr = el('p', 'bwb-temp-err', ''); ui.tempErr.hidden = true;
    ui.tempBody.append(ui.tempUl, ui.tempErr);
    tmp.append(ui.tempHead, ui.tempBody);
    ui.temp = tmp;
    S.temp.collapsed = readCollapsed();
    root.append(d, r, dock, tmp);
    document.body.append(root);
    S.ui = ui;
    setPill('LOADING');
    renderApprovals();
    return ui;
  }

  function scrollLog() {
    var l = S.ui && S.ui.log;
    if (l && S.stick) l.scrollTop = l.scrollHeight;
  }
  function notice(text, kind) {
    var ui = buildUI();
    ui.notice.hidden = !text;
    ui.notice.textContent = text || '';
    ui.notice.className = 'bwb-notice' + (kind ? ' bwb-' + kind : '');
  }
  function setPill(state) {
    var ui = buildUI();
    ui.pill.textContent = STATE_LABEL[state] || state || STATE_LABEL.UNKNOWN;
    ui.pill.dataset.s = state || 'UNKNOWN';
  }
  function setSetNote(text, kind) {
    var ui = buildUI();
    ui.setNote.textContent = text || '';
    ui.setNote.className = 'bwb-note' + (kind ? ' bwb-' + kind : '');
  }
  function kbNote(text, kind) {
    var ui = buildUI();
    ui.kbNote.textContent = text || '';
    ui.kbNote.className = 'bwb-note' + (kind ? ' bwb-' + kind : '');
  }
  function syncShift() {
    var ui = buildUI();
    ui.root.classList.toggle('bwb-shift', !ui.drawer.hidden || !ui.room.hidden);
    renderDock();
  }
  function renderDock() {
    var ui = S.ui;
    if (!ui) return;
    var show = !!(S.bot && S.selOpen && ui.drawer.hidden);
    ui.reopen.hidden = !show;
    if (show) ui.reopen.textContent = '打开 ' + S.bot.name;
  }

  /* ---------- 选中 Bot / 团队房间（挂接） ---------- */
  function readDetail() {
    var d = document.querySelector('#botsRoot .bo-detail');
    if (!d || !d.classList.contains('bo-on')) return null;
    var card = '', team = '';
    var dts = d.querySelectorAll('dt'), dds = d.querySelectorAll('dd');
    for (var i = 0; i < dts.length; i++) {
      var k = dts[i].textContent, v = dds[i] ? dds[i].textContent : '';
      if (k === '身份卡') card = v;
      else if (k === '团队') team = v === '—' ? '' : v;
    }
    var h = d.querySelector('h3');
    var name = h ? h.textContent : '';
    return card ? { card: card, team: team, name: name } : null;
  }
  function onSelectionMutate() {
    var cur = readDetail();
    if (!cur) {
      S.selOpen = false; S.selCard = null;
      renderDock();
      return;
    }
    var changed = !S.selOpen || cur.card !== S.selCard;
    S.selOpen = true; S.selCard = cur.card;
    // 不自动弹窗：页面刚打开时恢复的选中不弹抽屉，用户点过页面之后再选人才打开
    if (changed && S.userActed) openBot(cur.card, cur.name, cur.team);
    else renderDock();
  }
  function onDocClick(ev) {
    var t = ev.target;
    if (!t || typeof t.closest !== 'function') return;
    var card = t.closest('#botsRoot .bo-bottom .bo-card');
    if (!card) return;
    var b = card.querySelector('b');
    openRoom(b ? b.textContent : '');
  }

  /* ---------- Bot 抽屉 ---------- */
  function resetViews() {
    var ui = buildUI();
    ui.log.replaceChildren();
    ui.hist.textContent = '';
    ui.kbList.replaceChildren();
    kbNote('', '');
    ui.kbEd.hidden = true;
    setSetNote('', '');
    ui.input.value = '';
    notice('', '');
    ui.notice.hidden = true;
    renderBThumbs();
    setFormEnabled(false);
    setPill('LOADING');
    ui.interrupt.disabled = true;
    S.stick = true;
  }
  function setFormEnabled(on) {
    var f = buildUI().setForm;
    Array.prototype.forEach.call(f.querySelectorAll('.bwb-w'), function (c) { c.disabled = !on; });
  }
  function showPane(name) {
    var ui = buildUI();
    var bot = S.bot;
    if (bot) bot.pane = name;
    Object.keys(ui.panes).forEach(function (k) { ui.panes[k].hidden = k !== name; });
    Object.keys(ui.tabBtns).forEach(function (k) {
      var on = k === name;
      ui.tabBtns[k].setAttribute('aria-selected', String(on));
      ui.tabBtns[k].classList.toggle('bwb-on', on);
    });
    if (!bot) return;
    if (name === 'settings' && !bot.settingsLoaded) loadSettings(bot);
    if (name === 'knowledge' && !bot.kbLoaded) loadKnowledge();
    if (name === 'tasks') loadTasks();
  }

  async function openBot(card, name, team) {
    var ui = buildUI();
    var same = S.bot && S.bot.card === card;
    if (!same) {
      closeStream();
      revokeList(S.bot && S.bot.imgs);
      S.bot = {
        card: card, name: name || card, team: team || '', teamId: null, state: 'LOADING', alive: false,
        keys: new Map(), imgs: [],
        ctrl: null, bubble: null, tools: new Map(), sending: false, pane: 'chat',
        histLoaded: false, settingsLoaded: false, settingsLoading: false, kbLoaded: false,
        token: S.bot ? S.bot.token + 1 : 1
      };
      resetViews();
    } else {
      if (name) S.bot.name = name;
      if (team) S.bot.team = team;
    }
    var bot = S.bot;
    ui.title.textContent = bot.name;
    ui.kickId.textContent = bot.card;
    ui.kickId.title = bot.card;
    ui.drawer.hidden = false;
    ui.drawer.classList.remove('bwb-open');
    void ui.drawer.offsetWidth;
    ui.drawer.classList.add('bwb-open');
    syncShift();
    showPane(bot.pane || 'chat');
    if (!bot.ctrl) openStream(bot);     // 先接实时流，再取历史，避免丢事件
    if (!bot.histLoaded) loadHistory(bot);
    refreshStatus(bot);
    loadDirectory().catch(function () { /* 团队列表只影响设置页的下拉与审批的工作目录说明 */ });
  }
  function reopenBot() {
    if (S.bot) openBot(S.bot.card, S.bot.name, S.bot.team);
  }
  function closeBotDrawer() {
    var ui = buildUI();
    closeStream();
    ui.drawer.hidden = true;
    ui.drawer.classList.remove('bwb-open');
    syncShift();
  }
  /* ---------- 团队群聊（R3 接口：GET /rooms?team=、消息分页、POST 发言、SSE） ---------- */
  function roomCur(tk) { return !!S.room && S.room.token === tk; }
  function closeRoomStream() {
    if (S.room && S.room.ctrl) {
      try { S.room.ctrl.abort(); } catch (e) { /* 已结束 */ }
      S.room.ctrl = null;
    }
  }
  function closeRoom() {
    closeRoomStream();
    revokeList(S.room && S.room.imgs);
    if (S.room) clearTimeout(S.room.cancelT);
    S.room = null;
    var ui = buildUI();
    ui.room.hidden = true;
    rpReset(ui);
    renderRoomTemp();
    /* 关闭群聊时清掉看板状态（计划数据、返工输入、折叠） */
    ui.planBody.replaceChildren();
    ui.planSum.textContent = '长任务看板';
    ui.planBox.open = false;
    ui.reworkInput.value = '';
    syncShift();
  }
  function backToBot() {
    closeRoom();
    if (S.bot) openBot(S.bot.card, S.bot.name, S.bot.team);
  }
  function memberName(card) {
    var m = S.room && S.room.members.find(function (x) { return x.card_id === card; });
    return m ? m.name : nameOf(card);
  }
  function roomNotice(text, kind) {
    var ui = buildUI();
    ui.roomNotice.hidden = !text;
    ui.roomNotice.textContent = text || '';
    ui.roomNotice.className = 'bwb-notice' + (kind ? ' bwb-' + kind : '');
  }
  function hueOf(key) {
    var h = 0, k = String(key || '');
    for (var i = 0; i < k.length; i++) h = (h * 31 + k.charCodeAt(i)) >>> 0;
    return h % 360;
  }
  /* 消息头：圆形头像（名字首字，颜色按身份固定）+ 名字 + 附注 */
  function msgHead(node, name, key, mine, meta) {
    var c = mine ? 'hsl(210 12% 42%)' : 'hsl(' + hueOf(key || name) + ' 48% 42%)';
    node.style.setProperty('--bwb-c', c);
    var h = el('div', 'bwb-mh');
    h.append(el('span', 'bwb-av', Array.from(String(name || '?'))[0] || '?'), el('span', 'bwb-who', name));
    if (meta) h.append(el('span', 'bwb-meta', meta));
    return h;
  }
  /* 技能名：能在技能库里找到的 /名字 显示成高亮色，一眼看出调用的是不是真技能 */
  function skillKnown(name) {
    var n = String(name || '').toLowerCase();
    return !!S.skills && S.skills.some(function (x) { return x.name.toLowerCase() === n || (x.id || '').toLowerCase() === n; });
  }
  function plainText(parent, text) {
    var re = /(^|\s)\/([^\s\/]{1,60})/g, last = 0, m;
    while ((m = re.exec(text))) {
      if (!skillKnown(m[2])) continue;
      var at = m.index + m[1].length;
      if (at > last) parent.append(document.createTextNode(text.slice(last, at)));
      var sp = el('span', 'bwb-skilltok', '/' + m[2]);
      sp.title = '已识别的技能：Bot 会先加载它';
      parent.append(sp);
      last = at + 1 + m[2].length;
    }
    if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
  }
  function mdInline(parent, text) {
    var re = /\*\*([^*\n]+)\*\*|`([^`\n]+)`/g, last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) plainText(parent, text.slice(last, m.index));
      parent.append(m[1] !== undefined ? el('b', null, m[1]) : el('code', null, m[2]));
      last = re.lastIndex;
    }
    if (last < text.length) plainText(parent, text.slice(last));
  }
  /* 把正文按段落 / 标题 / 列表 / 引用拆开显示 */
  function mdRender(body, text) {
    body.replaceChildren();
    body.classList.add('bwb-md');
    var lines = String(text || '').replace(/\r/g, '').split('\n');
    var para = [], list = null, quote = null;
    function flushP() { if (para.length) { var p = el('p'); mdInline(p, para.join('\n')); body.append(p); para = []; } }
    function flush() { flushP(); list = null; quote = null; }
    lines.forEach(function (ln) {
      var t = ln.trim(), m;
      if (!t) { flush(); return; }
      if ((m = /^#{1,6}\s+(.*)$/.exec(t))) { flush(); var h = el('h4'); mdInline(h, m[1]); body.append(h); return; }
      if (/^(-{3,}|\*{3,})$/.test(t)) { flush(); body.append(el('hr')); return; }
      if ((m = /^(?:[-*•]|(\d+)[.、)])\s+(.*)$/.exec(t))) {
        flushP(); quote = null;
        var tag = m[1] ? 'OL' : 'UL';
        if (!list || list.tagName !== tag) { list = el(tag.toLowerCase()); body.append(list); }
        var li = el('li'); mdInline(li, m[2]); list.append(li); return;
      }
      if ((m = /^>\s?(.*)$/.exec(t))) {
        flushP(); list = null;
        if (!quote) { quote = el('blockquote'); body.append(quote); }
        else quote.append(el('br'));
        mdInline(quote, m[1]); return;
      }
      list = null; quote = null; para.push(ln);
    });
    flush();
  }
  function roomMsgNode(m) {
    if (m.role === 'system') {
      var s = el('div', 'bwb-sys', m.content || '');
      return s;
    }
    var mine = m.role === 'user';
    var who = mine ? '你' : (m.speaker || memberName(m.card_id) || 'Bot');
    var meta = [];
    if (!mine && m.hop) meta.push('第 ' + m.hop + ' 轮接话');
    if (m.created_at) meta.push(fmtTime(m.created_at));
    var node = el('div', 'bwb-msg bwb-' + (mine ? 'user' : 'assistant'));
    var body = el('div', 'bwb-body');
    var parts = splitAtts(m.content || '');
    if (mine) plainText(body, parts.text); else mdRender(body, parts.text);
    node.append(msgHead(node, who, m.card_id, mine, meta.join(' · ')), body);
    if (parts.atts.length) node.append(attsRow(parts.atts));
    if (Array.isArray(m.images) && m.images.length) imgRow(node, m.images);
    return node;
  }
  function roomScroll() {
    var l = buildUI().roomLog;
    if (S.rStick) l.scrollTop = l.scrollHeight;
  }
  function addRoomMessage(m) {
    var room = S.room;
    if (!room || !m || m.id === undefined || room.ids.has(m.id)) return;
    room.ids.add(m.id);
    buildUI().roomLog.append(roomMsgNode(m));
    roomScroll();
  }
  function renderTyping() {
    var ui = buildUI();
    var names = S.room ? Array.from(S.room.typing.values()) : [];
    ui.roomTyping.textContent = names.length ? names.join('、') + ' 正在输入…' : '';
  }
  function renderMembers(list) {
    var ui = buildUI();
    ui.roomMembers.replaceChildren();
    list.forEach(function (m) { ui.roomMembers.append(el('span', null, m.name)); });
  }
  function onRoomEvent(type, data) {
    var room = S.room;
    if (!room) return;
    var ui = buildUI();
    switch (type) {
      case 'room.message': {
        var m = data && data.message;
        if (!m) break;
        if ((m.role === 'bot' || m.role === 'assistant') && m.card_id && room.streams.has(m.card_id)) {
          var node = room.streams.get(m.card_id).parentNode;
          if (node) node.remove();
          room.streams.delete(m.card_id);
        }
        addRoomMessage(m);
        break;
      }
      case 'bot.typing': {
        if (!data || !data.card_id) break;
        if (data.state === 'start') room.typing.set(data.card_id, memberName(data.card_id));
        else room.typing.delete(data.card_id);
        renderTyping();
        break;
      }
      case 'bot.reply.delta': {
        if (!data || !data.card_id) break;
        var body = room.streams.get(data.card_id);
        if (!body) {
          var sn = roomMsgNode({ role: 'assistant', card_id: data.card_id, speaker: memberName(data.card_id), content: '' });
          ui.roomLog.append(sn);
          body = sn.lastChild;
          body.classList.remove('bwb-md');
          room.streams.set(data.card_id, body);
        }
        body.append(document.createTextNode(String(data.text || '')));
        roomScroll();
        break;
      }
      case 'plan.update': {
        room.planState = 'ok';
        setPlan(data && data.plan ? data.plan : null);
        break;
      }
      case 'error':
        roomNotice('群聊错误：' + (data && data.message ? data.message : '未知') + '（' + (data && data.code ? data.code : '—') + '）', 'err');
        break;
      default: break;
    }
  }
  function readSse(body, onEvent) {
    var reader = body.getReader();
    var dec = new TextDecoder('utf-8');
    var buf = '';
    function pump() {
      return reader.read().then(function (c) {
        if (c.done) return;
        buf = (buf + dec.decode(c.value, { stream: true })).replace(/\r\n/g, '\n');
        var at;
        while ((at = buf.indexOf('\n\n')) >= 0) {
          var ev = parseBlock(buf.slice(0, at));
          buf = buf.slice(at + 2);
          if (ev) onEvent(ev.type, ev.data);
        }
        return pump();
      });
    }
    return pump();
  }
  async function openRoomStream(roomId, tk) {
    var room = S.room;
    if (!roomCur(tk)) return;
    closeRoomStream();
    var ctrl = new AbortController();
    room.ctrl = ctrl;
    var headers = { Accept: 'text/event-stream' };
    var key = typeof authKey === 'function' ? authKey() : null;
    if (key) headers.Authorization = 'Bearer ' + key;
    var base = typeof API_BASE === 'string' ? API_BASE : '';
    var res;
    try {
      res = await fetch(base + RT + '/rooms/' + enc(roomId) + '/stream', { headers: headers, signal: ctrl.signal, cache: 'no-store' });
      if (!res.ok || !res.body) throw new Error('HTTP ' + res.status);
      await readSse(res.body, function (type, data) { if (roomCur(tk)) onRoomEvent(type, data); });
    } catch (e) {
      if (!ctrl.signal.aborted && roomCur(tk)) roomNotice('群聊实时流中断：' + errText(e), 'err');
    }
  }
  async function loadRoomMessages(tk, before) {
    var room = S.room;
    var ui = buildUI();
    var path = '/rooms/' + enc(room.id) + '/messages?limit=50' + (before !== undefined ? '&before=' + enc(before) : '');
    var rows = await rt(path);
    if (!roomCur(tk)) return null;
    var arr = Array.isArray(rows) ? rows : [];
    var fresh = arr.filter(function (m) { return m && m.id !== undefined && !room.ids.has(m.id); });
    fresh.forEach(function (m) { room.ids.add(m.id); });
    if (before === undefined) {
      fresh.forEach(function (m) { ui.roomLog.append(roomMsgNode(m)); });
      roomScroll();
    } else {
      var frag = document.createDocumentFragment();
      fresh.forEach(function (m) { frag.append(roomMsgNode(m)); });
      var h0 = ui.roomLog.scrollHeight;
      ui.roomLog.insertBefore(frag, ui.roomLog.firstChild);
      ui.roomLog.scrollTop += ui.roomLog.scrollHeight - h0;
    }
    if (arr.length) room.oldest = arr[0].id;
    ui.roomMore.hidden = arr.length < 50;
    return arr;
  }
  async function loadOlderMessages() {
    var room = S.room;
    if (!room || !room.id || room.oldest === null) return;
    var ui = buildUI();
    ui.roomMore.disabled = true;
    try { await loadRoomMessages(room.token, room.oldest); }
    catch (e) { if (roomCur(room.token)) roomNotice('加载更早消息失败：' + errText(e), 'err'); }
    finally { ui.roomMore.disabled = false; }
  }
  /* 群聊抽屉的统一入口：{teamId, teamName} 按团队（原行为不变）；{view, title} 按房间对象（项目大会：列表进入 / 新建后进入） */
  async function openRoomView(spec) {
    var ui = buildUI();
    var byView = !!(spec && spec.view);
    var title = byView ? String(spec.title || spec.view.name || spec.view.id) : (spec.teamName || spec.teamId);
    if (S.room) { closeRoomStream(); revokeList(S.room.imgs); clearTimeout(S.room.cancelT); }
    if (S.bot) closeBotDrawer();          // 群聊与 Bot 抽屉不叠放；返回按钮可回到 Bot
    S.room = {
      teamId: byView ? null : spec.teamId, assembly: byView, id: null, name: title, members: [], ids: new Set(), oldest: null,
      typing: new Map(), streams: new Map(), ctrl: null, pop: null, sending: false, imgs: [],
      mode: 'chat', modeBusy: false, plan: null, planState: 'loading', planErr: '', planBusy: false,
      reworkOpen: false, cancelArmed: false, cancelT: null,
      tempSnap: byView && spec.view && spec.view.temp === true ? spec.view : null,
      token: S.room ? S.room.token + 1 : 1
    };
    S.rStick = true;
    var tk = S.room.token;
    ui.roomTitle.textContent = title;
    ui.roomBack.hidden = !S.bot;
    /* 切换房间：清掉上一个房间的路由面板状态；「设置」只在团队群聊显示（项目大会、临时会议室不显示） */
    rpReset(ui);
    ui.roomRouteBtn.hidden = byView || !spec.teamId;
    ui.roomLog.replaceChildren();
    ui.roomMore.hidden = true;
    renderMembers([]);
    renderTyping();
    renderRThumbs();
    roomNotice('', '');
    ui.planBox.open = false; ui.reworkInput.value = '';
    renderModes(); renderPlan();
    var isTempView = byView && spec.view.temp === true;
    ui.roomMeta.textContent = isTempView ? '正在打开临时会议室…' : byView ? '正在打开项目大会…' : '正在取得团队群聊…';
    renderRoomTemp();
    ui.room.hidden = false;
    syncShift();
    try {
      var room = byView ? spec.view : await rt('/rooms?team=' + enc(spec.teamId));
      if (!roomCur(tk)) return;
      S.room.id = String(room.id);
      renderRoomTemp();
      S.room.mode = room.mode === 'plan' || room.mode === 'goal' ? room.mode : 'chat';
      renderModes();
      S.room.members = Array.isArray(room.members) ? room.members.map(function (m) { return { card_id: String(m.card_id), name: String(m.name || m.card_id) }; }) : [];
      renderMembers(S.room.members);
      ui.roomMeta.textContent = (isTempView ? '临时会议室' : byView ? '项目大会' : '团队群聊') + ' · 成员 ' + S.room.members.length + ' 人';
      await loadRoomMessages(tk);
      if (!roomCur(tk)) return;
      if (!ui.roomLog.childNodes.length) ui.roomLog.append(el('div', 'bwb-empty', '还没有消息。在下方发一句，或输入 @ 点名成员。'));
      loadPlan(tk);
      openRoomStream(S.room.id, tk);
    } catch (e) {
      if (!roomCur(tk)) return;
      ui.roomMeta.textContent = '';
      S.room.planState = 'ok'; S.room.planErr = '群聊未打开，长任务看板暂不可读。'; renderPlan();
      roomNotice('群聊不可用：' + errText(e) + '。可稍后重新' + (isTempView ? '从「临时会议室」列表打开。' : byView ? '从「项目大会」进入。' : '点「团队群聊」。'), 'err');
    }
  }
  function openGroupChat(teamId, teamName) {
    return openRoomView({ teamId: teamId, teamName: teamName });
  }
  async function openRoom(teamName) {
    var ui = buildUI();
    try { await loadDirectory(true); }
    catch (e) { ui.room.hidden = false; ui.roomTitle.textContent = teamName || '未命名团队'; roomNotice('团队列表读取失败：' + errText(e), 'err'); syncShift(); return; }
    var id = S.teamByName.get(teamName);
    if (!id) {
      ui.room.hidden = false; ui.roomTitle.textContent = teamName || '未命名团队'; ui.roomMeta.textContent = '';
      roomNotice('团队列表中没有该名称，无法打开群聊。', 'warn'); syncShift(); return;
    }
    openGroupChat(id, teamName);
  }
  function openBotTeamRoom() {
    var bot = S.bot;
    if (!bot) return;
    loadDirectory().catch(function () { /* 失败时用已知 id */ }).then(function () {
      var id = bot.teamId || S.teamByName.get(bot.team) || null;
      if (!id) { notice('无法确定所属团队，群聊未打开。', 'err'); return; }
      openGroupChat(id, bot.team || id);
    });
  }
  /* ---------- 斜杠菜单：输入 / 弹出技能列表（Bot 对话框与群聊框共用），/stop 只在群聊里出现 ---------- */
  function slashEls(kind) {
    var ui = buildUI();
    return kind === 'bot' ? { inp: ui.input, pop: ui.botPop } : { inp: ui.roomInput, pop: ui.roomPop };
  }
  function loadSkills() {
    if (!S.skillsP) {
      S.skillsP = rt('/skills').then(function (r) { S.skills = (r && r.skills) || []; return S.skills; }, function () { S.skillsP = null; S.skills = []; return []; });
    }
    return S.skillsP;
  }
  function hideSlash(kind) {
    if (!S.slash || S.slash.kind !== kind) return;
    S.slash = null;
    slashEls(kind).pop.hidden = true;
  }
  function renderSlash() {
    var st = S.slash;
    if (!st) return;
    var pop = slashEls(st.kind).pop;
    pop.replaceChildren();
    st.items.forEach(function (it, i) {
      var li = el('li', 'bwb-mi');
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', String(i === st.idx));
      li.append(el('b', null, '/' + it.name), el('span', 'bwb-muted', it.desc || ''));
      li.addEventListener('mousedown', function (ev) { ev.preventDefault(); chooseSlash(i); });
      pop.append(li);
      if (i === st.idx && li.scrollIntoView) li.scrollIntoView({ block: 'nearest' });
    });
    pop.hidden = false;
  }
  /* 返回 true = 光标正处在 /xxx 上（斜杠菜单接管） */
  function onSlashInput(kind) {
    var inp = slashEls(kind).inp;
    var pos = inp.selectionStart || 0;
    var m = /(^|\s)\/([^\s\/]*)$/.exec(inp.value.slice(0, pos));
    if (!m) { hideSlash(kind); return false; }
    var q = m[2].toLowerCase(), start = pos - m[2].length - 1;
    var show = function (all) {
      var cur = slashEls(kind).inp;
      if ((cur.selectionStart || 0) !== pos || cur.value.slice(start, pos) !== '/' + m[2]) return;   // 用户已经继续输入
      var base = kind === 'room' ? [{ name: 'stop', desc: '停止这个群里所有 Bot 的对话', raw: true }] : [];
      var items = base.concat(all).filter(function (x) {
        return !q || x.name.toLowerCase().indexOf(q) >= 0 || (x.id || '').indexOf(q) >= 0 || (x.desc || '').toLowerCase().indexOf(q) >= 0;
      }).slice(0, 40);
      if (!items.length) { hideSlash(kind); return; }
      S.slash = { kind: kind, start: start, end: pos, items: items, idx: 0 };
      renderSlash();
    };
    if (S.skills) show(S.skills); else loadSkills().then(show);
    return true;
  }
  function chooseSlash(i) {
    var st = S.slash;
    if (!st) return;
    var inp = slashEls(st.kind).inp, it = st.items[i], v = inp.value;
    var ins = '/' + it.name + ' ';
    inp.value = v.slice(0, st.start) + ins + v.slice(st.end);
    var caret = st.start + ins.length;
    inp.setSelectionRange(caret, caret);
    inp.focus();
    hideSlash(st.kind);
  }
  /* 菜单开着时接管上下键 / 回车 / Tab / Esc；返回 true = 已处理 */
  function slashKey(kind, ev) {
    var st = S.slash;
    if (!st || st.kind !== kind) return false;
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      var n = st.items.length;
      st.idx = (st.idx + (ev.key === 'ArrowDown' ? 1 : n - 1)) % n;
      renderSlash();
      return true;
    }
    if ((ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) || ev.key === 'Tab') { ev.preventDefault(); chooseSlash(st.idx); return true; }
    if (ev.key === 'Escape') { ev.preventDefault(); hideSlash(kind); return true; }
    return false;
  }
  /* ＋ 技能面板：点开 → 搜索 → 点选，插入到输入框光标处（/技能名 ） */
  function skillPanel(kind) {
    var p = el('div', 'bwb-skp'); p.hidden = true;
    var q = el('input', 'bwb-inp'); q.type = 'text'; q.placeholder = '搜索技能（名字或说明里的字）';
    var ul = el('ul');
    p._q = q; p._ul = ul; p._kind = kind;
    q.addEventListener('input', function () { fillSkillPanel(p); });
    q.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); p.hidden = true; slashEls(kind).inp.focus(); }
      if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); var f = ul.firstChild; if (f) f.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true })); }
    });
    p.append(q, ul);
    return p;
  }
  function fillSkillPanel(p) {
    var q = p._q.value.trim().toLowerCase();
    p._ul.replaceChildren();
    (S.skills || []).filter(function (x) {
      return !q || x.name.toLowerCase().indexOf(q) >= 0 || (x.id || '').indexOf(q) >= 0 || (x.desc || '').toLowerCase().indexOf(q) >= 0;
    }).slice(0, 60).forEach(function (it) {
      var li = el('li', 'bwb-mi');
      li.append(el('b', null, '/' + it.name), el('span', 'bwb-muted', it.desc || ''));
      li.addEventListener('mousedown', function (ev) {
        ev.preventDefault();
        var inp = slashEls(p._kind).inp, pos = inp.selectionStart || inp.value.length, v = inp.value;
        var pre = pos > 0 && !/\s/.test(v.charAt(pos - 1)) ? ' ' : '';
        var ins = pre + '/' + it.name + ' ';
        inp.value = v.slice(0, pos) + ins + v.slice(pos);
        var c = pos + ins.length; inp.setSelectionRange(c, c);
        p.hidden = true; inp.focus();
      });
      p._ul.append(li);
    });
    if (!p._ul.firstChild) p._ul.append(el('li', 'bwb-muted', (S.skills && S.skills.length) ? '没有匹配的技能' : '技能库不可用'));
  }
  function toggleSkillPanel(kind) {
    var ui = buildUI(), p = kind === 'bot' ? ui.bSkp : ui.rSkp;
    if (!p.hidden) { p.hidden = true; return; }
    hideSlash('bot'); hideSlash('room');
    p._q.value = '';
    p.hidden = false;
    loadSkills().then(function () { fillSkillPanel(p); p._q.focus(); });
  }
  function onRoomInput() {
    var room = S.room;
    var ui = buildUI();
    if (!room || !room.id) return;
    var pos = ui.roomInput.selectionStart || 0;
    if (onSlashInput('room')) { room.pop = null; return; }
    var m = /@([^\s@]*)$/.exec(ui.roomInput.value.slice(0, pos));
    if (!m) { hideMention(); return; }
    var q = m[1].toLowerCase();
    var items = room.members.filter(function (x) {
      return !q || x.name.toLowerCase().indexOf(q) >= 0 || x.card_id.toLowerCase().indexOf(q) >= 0;
    });
    // 其他团队也能 @：@团队名 会把整个团队拉进一间临时会议室
    var inRoom = new Set(room.members.map(function (x) { return x.card_id; }));
    (S.teams || []).forEach(function (t) {
      var cnt = 0, all = true;
      S.cardTeam.forEach(function (tid, card) { if (tid === t.id) { cnt++; if (!inRoom.has(card)) all = false; } });
      if (!cnt || all) return;
      if (q && String(t.name).toLowerCase().indexOf(q) < 0) return;
      items.push({ name: t.name, card_id: '整个团队 · ' + cnt + ' 人（临时会议室）' });
    });
    if (!items.length) { hideMention(); return; }
    room.pop = { start: pos - m[0].length, end: pos, items: items, idx: 0 };
    renderMention();
  }
  function renderMention() {
    var ui = buildUI();
    var room = S.room;
    if (!room || !room.pop) return;
    ui.roomPop.replaceChildren();
    room.pop.items.forEach(function (m, i) {
      var li = el('li', 'bwb-mi');
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', String(i === room.pop.idx));
      li.append(el('b', null, m.name), el('span', 'bwb-muted', m.card_id));
      li.addEventListener('mousedown', function (ev) { ev.preventDefault(); chooseMention(i); });
      ui.roomPop.append(li);
    });
    ui.roomPop.hidden = false;
  }
  function hideMention() {
    buildUI().roomPop.hidden = true;
    if (S.room) S.room.pop = null;
  }
  function chooseMention(i) {
    var room = S.room;
    var ui = buildUI();
    if (!room || !room.pop) return;
    var m = room.pop.items[i];
    var v = ui.roomInput.value;
    var ins = '@' + m.name + ' ';
    ui.roomInput.value = v.slice(0, room.pop.start) + ins + v.slice(room.pop.end);
    var caret = room.pop.start + ins.length;
    ui.roomInput.setSelectionRange(caret, caret);
    ui.roomInput.focus();
    hideMention();
  }
  function onRoomKey(ev) {
    if (slashKey('room', ev)) return;
    var room = S.room;
    if (room && room.pop) {
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        var n = room.pop.items.length;
        room.pop.idx = (room.pop.idx + (ev.key === 'ArrowDown' ? 1 : n - 1)) % n;
        renderMention();
        return;
      }
      if (ev.key === 'Enter' || ev.key === 'Tab') { ev.preventDefault(); chooseMention(room.pop.idx); return; }
      if (ev.key === 'Escape') { ev.preventDefault(); hideMention(); return; }
    }
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); sendRoomMsg(); }
  }
  async function sendRoomMsg() {
    var room = S.room;
    var ui = buildUI();
    if (!room || !room.id || room.sending) return;
    var text = ui.roomInput.value.trim();
    var imgs = room.imgs.slice();
    var files = pendingFilesOf('room').slice();
    if (files.some(function (x) { return x.state === 'uploading'; })) { roomNotice('附件上传中，请稍候再发送。', 'warn'); return; }
    var okFiles = files.filter(function (x) { return x.state === 'done'; });
    if (!text && !imgs.length && !okFiles.length) return;
    if (imgs.some(function (x) { return !x.data; })) { roomNotice('图片还在读取，请稍候再发送。', 'warn'); return; }
    room.sending = true;
    ui.roomSend.disabled = true;
    var full = withAtts(text, okFiles);
    markSending(imgs, true);
    markSending(okFiles, true);
    var body = { content: full };
    if (imgs.length) body.images = imgs.map(function (x) { return { mime: x.mime, data: x.data }; });
    try {
      var out = await rt('/rooms/' + enc(room.id) + '/messages', { method: 'POST', body: body });
      if (!roomCur(room.token)) return;
      ui.roomInput.value = '';
      dropSent(room.imgs, imgs);
      dropSent(room.files, okFiles);
      renderRThumbs();
      if (out && out.message) addRoomMessage(out.message);
      var badR = files.length - okFiles.length;
      if (badR > 0) roomNotice(badR + ' 个附件上传失败，未随消息发送（可移除或重试）。', 'warn');
    } catch (e) {
      markSending(imgs, false);
      markSending(okFiles, false);
      if (roomCur(room.token)) { renderRThumbs(); roomNotice('发送失败：' + errText(e), 'err'); }
    } finally {
      room.sending = false;
      syncSend('room');
    }
  }

  /* ---------- 群聊模式与长任务看板（B2）：PUT /rooms/:id/mode；GET /rooms/:id/plan；POST /rooms/:id/plan/:action；SSE plan.update ---------- */
  function renderModes() {
    var ui = buildUI(), room = S.room;
    var mode = room && room.mode ? room.mode : 'chat';
    ui.modeBtns.forEach(function (b) {
      var on = b.dataset.mode === mode;
      b.classList.toggle('bwb-on', on);
      b.setAttribute('aria-pressed', String(on));
      b.disabled = !room || !room.id || !!room.modeBusy;
    });
    ui.roomInput.placeholder = MODE_HINT[mode] || MODE_HINT.chat;
  }
  async function setMode(mode) {
    var room = S.room;
    if (!room || !room.id || room.modeBusy || (room.mode || 'chat') === mode) return;
    var tk = room.token, rid = room.id;
    room.modeBusy = true; renderModes();
    try {
      var view = await rt('/rooms/' + enc(rid) + '/mode', { method: 'PUT', body: { mode: mode } });
      if (!roomCur(tk)) return;
      var nm = view && typeof view === 'object' && (view.mode === 'plan' || view.mode === 'goal' || view.mode === 'chat') ? view.mode : mode;
      room.mode = nm;
      roomNotice(MODE_LABEL[nm] + '模式已切换。', 'ok');
    } catch (e) {
      if (roomCur(tk)) roomNotice('切换模式失败：' + errText(e) + '（仍为原模式）', 'err');
    } finally {
      if (roomCur(tk)) { room.modeBusy = false; renderModes(); }
    }
  }
  function planStatusLabel(s) { return PLAN_STATUS[s] || (s ? String(s) : '未知'); }
  function setPlan(p) {
    var room = S.room;
    if (!room) return;
    var had = !!room.plan;
    room.plan = p || null;
    room.planErr = '';
    if (room.plan && !had) buildUI().planBox.open = true;   // 第一次出现计划时展开
    renderPlan();
  }
  async function loadPlan(tk) {
    var room = S.room;
    if (!room || !room.id) return;
    try {
      var r = await rt('/rooms/' + enc(room.id) + '/plan');
      if (!roomCur(tk)) return;
      room.planState = 'ok';
      setPlan(r && r.plan ? r.plan : null);
    } catch (e) {
      if (!roomCur(tk)) return;
      if (e.status === 404) { room.planState = 'na'; room.plan = null; room.planErr = ''; renderPlan(); return; }
      room.planState = 'ok';
      room.planErr = '长任务读取失败：' + errText(e);
      renderPlan();
    }
  }
  function planActions(room, p) {
    var list = PLAN_ACTIONS[p.status];
    if (!list) return null;
    var row = el('div', 'bwb-acts bwb-plan-acts');
    list.forEach(function (a) {
      var key = a[0], b;
      if (key === 'cancel') b = btn(room.cancelArmed ? '再点一次确认取消' : '取消', 'bwb-btn bwb-danger', onCancelClick);
      else if (key === 'rework') b = btn(a[1], 'bwb-btn', function () { toggleRework(); });
      else b = btn(a[1], 'bwb-btn' + (PRIMARY_ACTS[key] ? ' bwb-primary' : ''), function () { planAction(key); });
      b.disabled = !!room.planBusy;
      row.append(b);
    });
    return row;
  }
  function onCancelClick() {
    var room = S.room;
    if (!room || room.planBusy) return;
    clearTimeout(room.cancelT);
    if (room.cancelArmed) { room.cancelArmed = false; planAction('cancel'); return; }
    room.cancelArmed = true;
    var tk = room.token;
    room.cancelT = setTimeout(function () { if (roomCur(tk)) { room.cancelArmed = false; renderPlan(); } }, 3000);
    renderPlan();
  }
  function toggleRework(force) {
    var room = S.room;
    if (!room) return;
    room.reworkOpen = force === undefined ? !room.reworkOpen : !!force;
    renderPlan();
    if (room.reworkOpen) buildUI().reworkInput.focus();
  }
  function submitRework() {
    var room = S.room;
    var ui = buildUI();
    if (!room || !room.id || room.planBusy) return Promise.resolve();
    var note = ui.reworkInput.value.trim();
    if (!note) { roomNotice('请填写返工说明。', 'warn'); return Promise.resolve(); }
    return planAction('rework', { note: note });
  }
  async function planAction(action, body) {
    var room = S.room;
    if (!room || !room.id || room.planBusy) return;
    var tk = room.token, rid = room.id;
    room.planBusy = true; room.cancelArmed = false; clearTimeout(room.cancelT);
    renderPlan();
    try {
      var opt = { method: 'POST' };
      if (body) opt.body = body;
      await rt('/rooms/' + enc(rid) + '/plan/' + enc(action), opt);
      if (!roomCur(tk)) return;
      if (action === 'rework') { buildUI().reworkInput.value = ''; room.reworkOpen = false; }
      roomNotice(PLAN_DONE[action] || '已提交。', 'ok');
      await loadPlan(tk);
    } catch (e) {
      if (!roomCur(tk)) return;
      if (e.status === 404) { room.planState = 'na'; room.plan = null; }
      else if (e.status === 409) { roomNotice('计划状态已变化，当前不能执行这个操作，已重新读取计划。', 'warn'); loadPlan(tk); }
      else roomNotice('操作失败：' + errText(e), 'err');
    } finally {
      if (roomCur(tk)) { room.planBusy = false; renderPlan(); }
    }
  }
  function renderPlan() {
    var ui = buildUI(), room = S.room;
    ui.planBody.replaceChildren();
    if (!room) { ui.planSum.textContent = '长任务看板'; return; }
    var p = room.plan;
    if (room.planState === 'na') {
      ui.planSum.textContent = '长任务看板 · 暂不可用';
      ui.planBody.append(el('p', 'bwb-psum', '长任务功能暂不可用（后端接口尚未上线），聊天不受影响。'));
      return;
    }
    if (!p && room.planErr) {
      ui.planSum.textContent = '长任务看板 · 读取失败';
      ui.planBody.append(el('p', 'bwb-note bwb-err', room.planErr));
      return;
    }
    if (!p) {
      ui.planSum.textContent = room.planState === 'loading' ? '长任务看板 · 读取中…' : '长任务看板 · 还没有长任务';
      return;
    }
    ui.planSum.textContent = '长任务看板 · ' + planStatusLabel(p.status);
    var head = el('div', 'bwb-plan-h');
    var st = el('span', 'bwb-st', planStatusLabel(p.status)); st.dataset.s = String(p.status || '');
    head.append(st, el('span', 'bwb-st', p.mode === 'goal' ? '目标' : '计划'), el('span', 'bwb-muted', '第 ' + (p.round || 1) + ' 轮'));
    var goal = el('p', 'bwb-goal', p.goal || '（无目标文字）');
    goal.title = p.goal ? String(p.goal) : '';
    ui.planBody.append(head, goal);
    var acts = planActions(room, p);
    if (acts) ui.planBody.append(acts);
    if (room.reworkOpen && p.status === 'acceptance') {
      ui.reworkGo.disabled = !!room.planBusy;
      ui.planBody.append(ui.reworkBox);
    }
    var steps = Array.isArray(p.steps) ? p.steps : [];
    var done = steps.filter(function (s) { return s && s.status === 'done'; }).length;
    var bar = el('i');
    bar.style.width = (steps.length ? Math.round(done * 100 / steps.length) : 0) + '%';
    var prog = el('div', 'bwb-prog', null); prog.append(bar);
    ui.planBody.append(el('span', 'bwb-muted', '已完成 ' + done + ' / 共 ' + steps.length + ' 步'), prog);
    var ul = el('ul', 'bwb-steps');
    steps.forEach(function (s, i) {
      if (!s || typeof s !== 'object') return;
      var li = el('li', 'bwb-step' + (s.status === 'running' ? ' bwb-run' : ''));
      var b = el('div', 'bwb-step-b');
      var m = el('div', 'bwb-step-m');
      var sst = el('span', 'bwb-step-st', STEP_STATUS[s.status] || String(s.status || '未知'));
      sst.dataset.s = String(s.status || '');
      m.append(el('span', null, '负责人：' + String(s.owner_name || s.owner_card || '—')), sst);
      b.append(el('div', 'bwb-step-t', String(s.title || '（无标题）')), m);
      if (s.note) b.append(el('div', 'bwb-step-n', String(s.note)));
      li.append(el('span', 'bwb-step-no', String(s.seq !== undefined && s.seq !== null ? s.seq : i + 1)), b);
      ul.append(li);
    });
    ui.planBody.append(ul);
    if (p.summary) ui.planBody.append(el('div', 'bwb-lbl', '牵头人总结'), el('p', 'bwb-psum', String(p.summary)));
  }

  /* ---------- 团队模型路由（设置面板）：GET/PUT /api/bot-runtime/teams/:teamId/routes；通道与获取模型走看板 /api/memory/vector/route-channels、route-models ---------- */
  function rpCur() {
    var room = S.room;
    return room && room.teamId && room.rp && room.rp.draft ? room.rp : null;
  }
  function rpClone(d) {
    return { strategy: d.strategy, routes: d.routes.map(function (r) { return { channel_id: r.channel_id, model: r.model, enabled: r.enabled }; }) };
  }
  function rpNorm(d) {
    return JSON.stringify({
      strategy: d.strategy,
      routes: d.routes.map(function (r) { return { channel_id: r.channel_id || '', model: String(r.model || '').trim(), enabled: r.enabled !== false }; })
    });
  }
  function rpDirty(rp) { return !!(rp && rp.base && rp.draft) && rpNorm(rp.draft) !== rpNorm(rp.base); }
  function rpState(room) {
    if (!room.rp) room.rp = { loaded: false, na: false, err: '', busy: false, saving: false, base: null, draft: null, meta: [], eff: null, chans: [], chanErr: '', models: {} };
    return room.rp;
  }
  function rpChanLabel(c) {
    var s = (c.team || '未分团队') + ' / ' + c.name + ' · ' + (c.protocol || '未知协议');
    // Bot 走 OpenAI 协议（chat_completions）和 Anthropic 协议都行；别的协议（如 responses）要借同一上游的通道转接
    if (c.protocol === 'chat_completions') return c.usable ? s : s + ' · 通道不可用';
    if (c.protocol === 'anthropic_messages') return s;
    return c.via ? s + ' · 经 ' + c.via + ' 转接' : s + ' · 同一上游没有可转接的通道';
  }
  /* 把 GET / PUT 的返回拆成「已保存值」（base）与元信息（meta：note、usable、compatible、channel_name） */
  function rpApply(room, v) {
    var rp = rpState(room), arr = v && Array.isArray(v.routes) ? v.routes : [];
    rp.base = {
      strategy: v && v.strategy === 'spread' ? 'spread' : 'failover',
      routes: arr.map(function (r) {
        return { channel_id: r && r.channel_id != null ? String(r.channel_id) : '', model: r && r.model != null ? String(r.model) : '', enabled: (r && r.enabled) !== false };
      })
    };
    rp.meta = arr.map(function (r) { return r || {}; });
    rp.eff = v && v.effective && typeof v.effective === 'object' ? v.effective : null;
    rp.loaded = true; rp.na = false; rp.err = '';
  }
  function rpChannelsFetch() {
    return gw('/api/memory/vector/route-channels').then(function (r) {
      var arr = Array.isArray(r) ? r : (r && Array.isArray(r.channels) ? r.channels : []);
      return {
        list: arr.filter(function (x) { return x && x.id !== undefined && x.id !== null; }).map(function (x) {
          return {
            id: String(x.id), name: String(x.name !== undefined && x.name !== null ? x.name : x.id),
            team: String(x.team_name || ''), protocol: String(x.protocol || ''), usable: x.usable !== false,
            host: String(x.host || '').toLowerCase(), via: ''
          };
        }).map(function (c, _i, all) {
          if (c.protocol !== 'anthropic_messages' && c.protocol !== 'chat_completions' && c.host) {
            var sib = all.filter(function (o) { return o.protocol === 'chat_completions' && o.usable && o.host === c.host; })[0] ||
              all.filter(function (o) { return o.protocol === 'anthropic_messages' && o.host === c.host && /^[A-Za-z0-9_.-]{1,64}$/.test(o.name); })[0];
            if (sib) c.via = sib.name;
          }
          return c;
        }),
        err: ''
      };
    }, function (e) { return { list: [], err: errText(e) }; });
  }
  /* 展开面板时才拉：路由 + 通道列表并发读取；有未保存改动时保留草稿，只刷新已保存值 */
  async function rpLoad() {
    var room = S.room;
    if (!room || !room.teamId) return;
    var tk = room.token, rp = rpState(room);
    rp.busy = true;
    rpDraw();
    var got = await Promise.all([
      rt('/teams/' + enc(room.teamId) + '/routes').then(function (v) { return { v: v }; }, function (e) { return { e: e }; }),
      rpChannelsFetch()
    ]);
    if (!roomCur(tk)) return;
    var dirty = rpDirty(rp);
    rp.busy = false;
    rp.chans = got[1].list; rp.chanErr = got[1].err;
    if (got[0].e) {
      if (got[0].e.status === 404) { rp.na = true; rp.err = ''; }
      else { rp.na = false; rp.err = '团队路由读取失败：' + errText(got[0].e); }
    } else {
      rpApply(room, got[0].v);
      if (!dirty || !rp.draft) rp.draft = rpClone(rp.base);
    }
    rpDraw();
  }
  function rpChanOptions(sel, cur, rp) {
    sel.replaceChildren();
    var ph = el('option', null, '— 选择通道 —'); ph.value = ''; sel.append(ph);
    var seen = {};
    rp.chans.forEach(function (c) {
      var o = el('option', null, rpChanLabel(c));
      o.value = c.id;
      var okc = c.protocol === 'chat_completions' ? c.usable : (c.protocol === 'anthropic_messages' || !!c.via);
      if (!okc) o.disabled = true;   // 用不了的通道置灰
      seen[c.id] = true;
      sel.append(o);
    });
    if (cur && !seen[cur]) {   // 已保存但不在可选列表里（通道被删 / 读取失败）：照样显示，便于看见问题
      var m = (rp.meta || []).find(function (x) { return x && String(x.channel_id) === cur; });
      var o2 = el('option', null, (m && m.channel_name ? String(m.channel_name) : cur) + '（不在可选列表中）');
      o2.value = cur; sel.append(o2);
    }
    sel.value = cur || '';
  }
  function rpRouteIndex(rp, e) {
    var i = (rp.meta || []).findIndex(function (m) {
      return !!m && m.enabled !== false && m.compatible === true && m.usable === true &&
        String(m.channel_name || '') === String(e.channel_name || '') && (!m.model || m.model === e.model);
    });
    return i + 1;   // 0 = 没对上（显示「团队路由」不带序号）
  }
  function rpEffText(rp) {
    var e = rp.eff;
    if (!e) return '当前生效：自动挑选（没有配置路由，或路由全部不可用）';
    var nm = e.channel_name || e.channel_id || '未知通道';
    var model = e.model ? String(e.model) : '通道默认模型';
    var src = '自动';
    if (e.source === 'team_route') {
      var n = rpRouteIndex(rp, e);
      src = n ? '团队路由第 ' + n + ' 条' : '团队路由';
    }
    return '当前生效：' + nm + ' · ' + model + '（来源：' + src + '）';
  }
  function rpRowHint(rp, i, r) {
    var ch = r.channel_id || '', ms = ch ? rp.models[ch] : null;
    if (ms && ms.msg) return { t: ms.msg, k: 'warn' };
    var b = rp.base && rp.base.routes[i], m = rp.meta[i];
    if (b && m && m.note && b.channel_id === ch && b.model === String(r.model || '').trim()) return { t: String(m.note), k: 'warn' };
    var cc = rp.chans.filter(function (x) { return x.id === ch; })[0];
    if (cc && cc.via) return { t: '这条通道的协议 Bot 用不了：会改走同一上游的「' + cc.via + '」通道，用这里填的模型（留空用这条通道的默认模型），费用记在「' + cc.via + '」通道上。', k: 'info' };
    return null;
  }
  function rpRowNode(rp, r, i) {
    var n = rp.draft.routes.length, busy = !!(rp.busy || rp.saving);
    var li = el('li', 'bwb-rp-row');
    var top = el('div', 'bwb-rp-r');
    var sel = el('select', 'bwb-inp');
    sel.setAttribute('aria-label', '第 ' + (i + 1) + ' 条：通道');
    rpChanOptions(sel, r.channel_id, rp);
    sel.disabled = busy;
    sel.addEventListener('change', function () { r.channel_id = sel.value; rpDraw(); });
    top.append(el('span', 'bwb-rp-no', String(i + 1)), sel);
    /* 模型输入框 + 该行的 datalist（获取模型的结果放进这里） */
    var mrow = el('div', 'bwb-rp-r');
    var dl = el('datalist'); dl.id = 'bwbRpDl' + i;
    var ms = r.channel_id ? rp.models[r.channel_id] : null;
    ((ms && ms.names) || []).forEach(function (nm) { var o = el('option'); o.value = nm; dl.append(o); });
    var inp = el('input', 'bwb-inp'); inp.type = 'text'; inp.maxLength = 100;
    inp.value = r.model || ''; inp.placeholder = '模型名（留空 = 通道默认模型）';
    inp.setAttribute('list', dl.id); inp.setAttribute('aria-label', '第 ' + (i + 1) + ' 条：模型名');
    inp.disabled = busy;
    inp.addEventListener('input', function () { r.model = inp.value; rpFoot(); });   // 输入时只刷新底部，不重建行，免得丢焦点
    var fb = btn(ms && ms.busy ? '获取中…' : '获取模型', 'bwb-btn', function () { rpFetchModels(i); });
    fb.disabled = busy || !r.channel_id || !!(ms && ms.busy);
    fb.title = r.channel_id ? '从这个通道取模型名，放进输入框的候选里' : '先选一条通道';
    mrow.append(inp, fb, dl);
    var ctl = el('div', 'bwb-rp-r');
    var ck = el('input'); ck.type = 'checkbox'; ck.checked = r.enabled !== false; ck.disabled = busy;
    ck.addEventListener('change', function () { r.enabled = ck.checked; rpFoot(); });
    var ckl = el('label', 'bwb-rp-ck'); ckl.append(ck, el('span', null, '启用'));
    var up = btn('上移', 'bwb-btn', function () { rpMove(i, -1); }); up.disabled = busy || i === 0;
    var dn = btn('下移', 'bwb-btn', function () { rpMove(i, 1); }); dn.disabled = busy || i >= n - 1;
    var del = btn('删除', 'bwb-btn bwb-danger', function () { rpDelete(i); }); del.disabled = busy;
    ctl.append(ckl, up, dn, del);
    li.append(top, mrow, ctl);
    var h = rpRowHint(rp, i, r);
    if (h) li.append(el('p', 'bwb-rp-hint bwb-' + h.k, h.t));
    return li;
  }
  /* 底部与顶部一行：只改按钮状态、文字，不重建行 */
  function rpFoot() {
    var ui = buildUI(), room = S.room, rp = room && room.teamId ? room.rp : null;
    if (!rp) return;
    var na = !!rp.na, ready = !!rp.draft && !na, busy = !!(rp.busy || rp.saving);
    var msg = '', kind = '';
    if (na) msg = '团队模型路由暂不可用（后端接口尚未上线，HTTP 404）。聊天不受影响。';
    else if (rp.err) { msg = rp.err; kind = 'err'; }
    else if (rp.busy && !ready) msg = '读取中…';
    else if (ready && rp.chanErr) { msg = '通道列表读取失败：' + rp.chanErr + '（下拉里只显示已保存的通道）'; kind = 'warn'; }
    ui.rpNote.textContent = msg;
    ui.rpNote.className = 'bwb-note' + (kind ? ' bwb-' + kind : '');
    ui.rpNote.hidden = !msg;
    ui.rpEff.hidden = !ready; ui.rpStratBox.hidden = !ready; ui.rpStratHint.hidden = !ready; ui.rpRows.hidden = !ready; ui.rpFoot.hidden = !ready;
    if (!ready) { ui.rpEff.textContent = ''; return; }
    var d = rp.draft, dirty = rpDirty(rp);
    ui.rpEff.textContent = rpEffText(rp);
    ui.rpStratBtns.forEach(function (b) {
      var on = b.dataset.v === d.strategy;
      b.classList.toggle('bwb-on', on); b.setAttribute('aria-pressed', String(on)); b.disabled = busy;
    });
    var sh = RP_STRATS.find(function (s) { return s.v === d.strategy; });
    ui.rpStratHint.textContent = sh ? sh.h : '';
    var full = d.routes.length >= RP_MAX;
    ui.rpAdd.disabled = busy || full;
    ui.rpAdd.title = full ? '最多 8 条' : '';
    ui.rpSave.disabled = busy;
    ui.rpSave.classList.toggle('bwb-primary', dirty);
    ui.rpSave.title = dirty ? '有未保存的更改：保存后下次会话生效' : '没有改动；也可以再保存一次';
    ui.rpRestore.disabled = busy || !dirty;
    ui.rpDirty.hidden = !dirty;
  }
  function rpDraw() {
    var ui = buildUI(), room = S.room, rp = room && room.teamId ? room.rp : null;
    if (!rp) return;
    ui.rpRows.replaceChildren();
    if (rp.draft && !rp.na) {
      rp.draft.routes.forEach(function (r, i) { ui.rpRows.append(rpRowNode(rp, r, i)); });
      if (!rp.draft.routes.length) ui.rpRows.append(el('li', 'bwb-empty', '还没有路由：保存后网关会自动挑一条能用的通道（优先叫 default 的）。'));
    }
    rpFoot();
  }
  function rpMove(i, dir) {
    var rp = rpCur();
    if (!rp || rp.busy || rp.saving) return;
    var a = rp.draft.routes, j = i + dir;
    if (j < 0 || j >= a.length) return;
    var t = a[i]; a[i] = a[j]; a[j] = t;
    rpDraw();
  }
  function rpDelete(i) {
    var rp = rpCur();
    if (!rp || rp.busy || rp.saving) return;
    rp.draft.routes.splice(i, 1);
    rpDraw();
  }
  function rpAddRow() {
    var rp = rpCur();
    if (!rp || rp.busy || rp.saving || rp.draft.routes.length >= RP_MAX) return;
    rp.draft.routes.push({ channel_id: '', model: '', enabled: true });
    rpDraw();
  }
  function rpSetStrat(v) {
    var rp = rpCur();
    if (!rp || rp.busy || rp.saving) return;
    rp.draft.strategy = v === 'spread' ? 'spread' : 'failover';
    rpDraw();
  }
  function rpRestore() {
    var rp = rpCur();
    if (!rp || !rp.base || rp.busy || rp.saving) return;
    rp.draft = rpClone(rp.base);
    rpDraw();
  }
  /* 获取模型：看板 route-models（同一套通道取模型）；失败只在该行提示，不弹错 */
  async function rpFetchModels(i) {
    var room = S.room, rp = rpCur();
    if (!rp) return;
    var tk = room.token, r = rp.draft.routes[i];
    if (!r || !r.channel_id) return;
    var ch = r.channel_id;
    var ms = rp.models[ch] || (rp.models[ch] = { names: [], busy: false, msg: '' });
    if (ms.busy) return;
    ms.busy = true; ms.msg = '';
    rpDraw();
    try {
      var res = await gw('/api/memory/vector/route-models', { method: 'POST', body: { channel_id: ch, any_protocol: true } });
      if (!roomCur(tk)) return;
      if (!res || res.ok === false) {
        var em = res && res.error;
        throw new Error(typeof em === 'string' ? em : (em && em.message) || '接口没有返回模型列表');
      }
      ms.names = (Array.isArray(res.models) ? res.models : []).map(function (x) {
        return typeof x === 'string' ? x : String((x && (x.id || x.name)) || '');
      }).filter(Boolean);
      ms.msg = ms.names.length ? '' : '这个通道没有返回模型名，可手动输入。';
    } catch (e) {
      if (!roomCur(tk)) return;
      ms.msg = e && e.status === 404 ? '获取模型接口尚未上线（HTTP 404），可手动输入模型名。' : '获取模型失败：' + errText(e) + '（可手动输入模型名）';
    } finally {
      if (roomCur(tk)) { ms.busy = false; rpDraw(); }
    }
  }
  /* 保存：空行（没选通道也没填模型）不提交；有模型没通道的行先提示。成功后用返回值刷新，提示「下次会话生效」 */
  async function rpSave() {
    var room = S.room, rp = rpCur();
    if (!rp || rp.busy || rp.saving) return;
    var tk = room.token, tid = room.teamId;
    var out = [], bad = '';
    rp.draft.routes.forEach(function (r, i) {
      var ch = r.channel_id || '', md = String(r.model || '').trim();
      if (!ch && !md) return;
      if (!ch) { if (!bad) bad = '第 ' + (i + 1) + ' 条还没选通道。'; return; }
      if (md.length > 100) { if (!bad) bad = '第 ' + (i + 1) + ' 条的模型名超过 100 字。'; return; }
      out.push({ channel_id: ch, model: md, enabled: r.enabled !== false });
    });
    if (bad) { roomNotice(bad, 'warn'); return; }
    rp.saving = true;
    rpDraw();
    try {
      var v = await rt('/teams/' + enc(tid) + '/routes', { method: 'PUT', body: { routes: out, strategy: rp.draft.strategy } });
      if (!roomCur(tk)) return;
      if (v && Array.isArray(v.routes)) { rpApply(room, v); rp.draft = rpClone(rp.base); }
      else await rpLoad();   // 返回不是约定形状：回读一次，以网关为准
      if (roomCur(tk)) roomNotice('已保存，下次会话生效。', 'ok');
    } catch (e) {
      if (roomCur(tk)) roomNotice('保存失败：' + errText(e), 'err');
    } finally {
      if (roomCur(tk)) { rp.saving = false; rpDraw(); }
    }
  }
  function toggleRoutePanel() {
    var room = S.room;
    if (!room || !room.teamId) return;
    var ui = buildUI();
    var open = ui.rPanel.hidden;
    ui.rPanel.hidden = !open;
    ui.roomRouteBtn.setAttribute('aria-expanded', String(open));
    if (open) rpLoad();   // 展开时才拉数据
  }
  /* 切换房间 / 关闭群聊：收起面板并清掉其中的内容（草稿随房间对象一起丢弃） */
  function rpReset(ui) {
    ui.rPanel.hidden = true;
    ui.roomRouteBtn.hidden = true;
    ui.roomRouteBtn.setAttribute('aria-expanded', 'false');
    ui.rpRows.replaceChildren();
    ui.rpEff.textContent = '';
    ui.rpNote.textContent = ''; ui.rpNote.hidden = true;
  }

  /* ---------- 任务（看板 /api/bot-tasks 只读；交给执行 = 运行时 run 接口） ---------- */
  var TASK_LABEL = { backlog: '待规划', todo: '待开始', in_progress: '进行中', in_review: '待审核', done: '已完成', blocked: '阻塞' };
  async function loadTasks() {
    var bot = S.bot;
    if (!bot) return;
    var ui = buildUI();
    ui.taskNote.textContent = '读取任务…';
    try {
      var r = await gw('/api/bot-tasks');   // 与 bot-cluster.js 相同的只读列表；按身份卡在本地过滤
      if (!isCur(bot)) return;
      var all = r && Array.isArray(r.tasks) ? r.tasks : [];
      var mine = all.filter(function (t) { return t && t.card_id === bot.card && !t.cancelled; });
      renderTasks(mine);
      ui.taskNote.textContent = '指派给本 Bot 的任务 ' + mine.length + ' 条';
    } catch (e) {
      if (isCur(bot)) ui.taskNote.textContent = '任务读取失败：' + errText(e);
    }
  }
  function renderTasks(list) {
    var ui = buildUI();
    ui.taskList.replaceChildren();
    if (!list.length) { ui.taskList.append(el('li', 'bwb-empty', '没有指派给本 Bot 的任务。在看板任务卡上把任务分给它即可。')); return; }
    list.forEach(function (t) {
      var li = el('li', 'bwb-li');
      var h = el('div', 'bwb-ap-h');
      h.append(el('b', null, t.title || '（无标题）'), el('span', 'bwb-chip', TASK_LABEL[t.status] || t.status || '未知'), el('span', 'bwb-muted', 'id ' + t.id));
      li.append(h);
      if (t.body) li.append(el('pre', 'bwb-pre', clip(t.body, 800)));
      var act = el('div', 'bwb-acts');
      var note = el('span', 'bwb-muted', '');
      if (t.status === 'todo') {
        var b = btn('交给它执行', 'bwb-btn bwb-primary', null);
        b.addEventListener('click', function () { runTask(t, b); });
        act.append(b);
      } else if (t.status === 'backlog') note.textContent = '待规划：先在看板把任务移到「待开始」，再交给它执行。';
      else if (t.status === 'in_progress') note.textContent = '执行中（运行时正在干活）。';
      else if (t.status === 'in_review') note.textContent = '待你确认：Bot 已提交完成候选。请在看板任务卡上确认完成。';
      else if (t.status === 'blocked') note.textContent = '阻塞：请在看板查看原因后处理。';
      else if (t.status === 'done') note.textContent = '已完成。';
      act.prepend(note);
      li.append(act);
      ui.taskList.append(li);
    });
  }
  function uuid() {
    if (window.crypto && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    var a = new Uint8Array(16);
    crypto.getRandomValues(a);
    return Array.from(a, function (x) { return x.toString(16).padStart(2, '0'); }).join('');
  }
  /* 写请求带 Idempotency-Key 请求头。看板 api() 不支持自定义请求头，这一个写请求改用同一 Bearer 的 fetch（与 SSE 相同）。
   * 响应信封与错误解析与 rt() 一致：错误取 error.message（兼容旧字符串）。 */
  async function runRequest(card, taskId, idemKey) {
    var headers = { 'Content-Type': 'application/json', Accept: 'application/json', 'Idempotency-Key': idemKey };
    var key = typeof authKey === 'function' ? authKey() : null;
    if (key) headers.Authorization = 'Bearer ' + key;
    var base = typeof API_BASE === 'string' ? API_BASE : '';
    var res = await fetch(base + RT + '/bots/' + enc(card) + '/tasks/' + enc(taskId) + '/run', {
      method: 'POST', headers: headers, body: JSON.stringify({ expected_state: 'todo' }), cache: 'no-store'
    });
    var text = await res.text();
    var data = null;
    if (text) { try { data = JSON.parse(text); } catch (e) { data = text; } }
    if (!res.ok) {
      var m = data && typeof data === 'object' && data.error !== undefined
        ? (typeof data.error === 'string' ? data.error : (data.error && data.error.message) || '')
        : '';
      var err = new Error(m || ('HTTP ' + res.status));
      err.status = res.status;
      err.code = (data && data.error && data.error.code) || (data && data.code) || null;
      throw err;
    }
    return data && data.ok === true ? data.data : data;
  }
  async function runTask(t, b) {
    var bot = S.bot;
    if (!bot) return;
    // 同一任务的重试复用同一 Key：网络抖动重试不会重复投递
    if (!bot.keys.has(t.id)) bot.keys.set(t.id, uuid());
    b.disabled = true;
    try {
      var out = await runRequest(bot.card, t.id, bot.keys.get(t.id));
      if (!isCur(bot)) return;
      bot.keys.delete(t.id);
      notice(out && out.idempotent ? '该任务此前已交给它执行（重复提交，未重复投递）。' : '已交给它执行，进度见对话页。', 'ok');
      loadTasks();
    } catch (e) {
      if (isCur(bot)) notice('交给执行失败：' + errText(e), 'err');
      b.disabled = false;
    }
  }

  /* ---------- 状态 ---------- */
  function applyStatus(st) {
    var bot = S.bot;
    if (!bot || !st || typeof st !== 'object') return;
    if (typeof st.state === 'string') bot.state = st.state;
    if (typeof st.alive === 'boolean') bot.alive = st.alive;
    if (st.team_id) bot.teamId = String(st.team_id);
    setPill(bot.state);
    buildUI().interrupt.disabled = !BUSY[bot.state];
    if (st.last_error_code) buildUI().pill.title = '最近错误码：' + String(st.last_error_code);
  }
  async function refreshStatus(bot) {
    try {
      var st = await rt('/bots/' + enc(bot.card) + '/status');
      if (!isCur(bot)) return;
      applyStatus(st);
    } catch (e) {
      if (!isCur(bot)) return;
      if (e.status === 404) { bot.state = 'NOT_REGISTERED'; setPill('NOT_REGISTERED'); buildUI().interrupt.disabled = true; }
      else { setPill('UNKNOWN'); notice('状态读取失败：' + errText(e), 'err'); }
    }
  }
  async function interruptBot() {
    var bot = S.bot;
    if (!bot) return;
    var ui = buildUI();
    ui.interrupt.disabled = true;
    try {
      await rt('/bots/' + enc(bot.card) + '/interrupt', { method: 'POST' });
      if (isCur(bot)) notice('已发送中断请求。', 'ok');
    } catch (e) {
      if (isCur(bot)) notice(e.status === 409 ? '当前没有运行中的回合，无需中断（HTTP 409）。' : '中断失败：' + errText(e), 'err');
    }
    refreshStatus(bot);
  }

  /* ---------- 实时流（fetch + ReadableStream 解析 SSE） ---------- */
  function closeStream() {
    var bot = S.bot;
    if (bot && bot.ctrl) {
      try { bot.ctrl.abort(); } catch (e) { /* 已结束 */ }
      bot.ctrl = null;
    }
  }
  function parseBlock(block) {
    var type = 'message', data = [];
    var lines = block.split('\n');
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (!ln || ln.charAt(0) === ':') continue;
      var idx = ln.indexOf(':');
      var f = idx < 0 ? ln : ln.slice(0, idx);
      var v = idx < 0 ? '' : ln.slice(idx + 1);
      if (v.charAt(0) === ' ') v = v.slice(1);
      if (f === 'event') type = v;
      else if (f === 'data') data.push(v);
    }
    if (!data.length) return null;
    var payload;
    try { payload = JSON.parse(data.join('\n')); } catch (e) { payload = data.join('\n'); }
    return { type: type, data: payload };
  }
  async function openStream(bot) {
    var ctrl = new AbortController();
    bot.ctrl = ctrl;
    var headers = { Accept: 'text/event-stream' };
    var key = typeof authKey === 'function' ? authKey() : null;
    if (key) headers.Authorization = 'Bearer ' + key;
    var base = typeof API_BASE === 'string' ? API_BASE : '';
    var res;
    try {
      res = await fetch(base + RT + '/bots/' + enc(bot.card) + '/stream', { headers: headers, signal: ctrl.signal, cache: 'no-store' });
    } catch (e) {
      if (ctrl.signal.aborted || !isCur(bot)) return;
      bot.ctrl = null;
      notice('实时流连接失败：' + (e && e.message ? e.message : e), 'err');
      return;
    }
    if (!res.ok || !res.body) {
      if (bot.ctrl === ctrl) bot.ctrl = null;
      if (isCur(bot)) notice('实时流未连接（HTTP ' + res.status + '）。' + (res.status === 404 ? '运行时尚未登记该 Bot。' : ''), 'err');
      return;
    }
    var reader = res.body.getReader();
    var dec = new TextDecoder('utf-8');
    var buf = '';
    try {
      for (;;) {
        var c = await reader.read();
        if (c.done) break;
        buf = (buf + dec.decode(c.value, { stream: true })).replace(/\r\n/g, '\n');
        var at;
        while ((at = buf.indexOf('\n\n')) >= 0) {
          var block = buf.slice(0, at);
          buf = buf.slice(at + 2);
          var ev = parseBlock(block);
          if (ev) onSse(bot, ev.type, ev.data);
        }
      }
      if (isCur(bot) && bot.ctrl === ctrl) { bot.ctrl = null; notice('实时流已由服务端关闭。', 'warn'); }
    } catch (e) {
      if (!ctrl.signal.aborted && isCur(bot)) { bot.ctrl = null; notice('实时流中断：' + (e && e.message ? e.message : e), 'err'); }
    }
  }
  function onSse(bot, type, data) {
    if (!isCur(bot)) return;
    switch (type) {
      case 'status': applyStatus(data); break;
      case 'assistant':
        if (data && typeof data.text === 'string') appendAssistant(bot, data.text, data.delta === true);
        break;
      case 'tool_use': endBubble(bot); addToolUse(bot, data); break;
      case 'tool_result': addToolResult(bot, data); break;
      case 'approval_request': addApproval(bot.card, data); break;
      case 'approval_decided':
        if (data && data.id !== undefined) removeApproval(data.id);
        break;
      case 'done':
        endBubble(bot);
        if (data && data.is_error) notice('本轮以错误结束（' + (data.subtype || 'unknown') + '）。', 'warn');
        refreshStatus(bot);
        break;
      case 'error':
        notice('运行时错误：' + (data && data.message ? data.message : '未知') + '（' + (data && data.code ? data.code : '—') + '）', 'err');
        break;
      default: break;
    }
  }

  /* ---------- 对话渲染 ---------- */
  function msgNode(name, role, text) {
    var b = el('div', 'bwb-msg bwb-' + role);
    var mine = role === 'user', body = el('div', 'bwb-body');
    var atts = [];
    if (!text) body.textContent = '';
    else {
      var s = splitAtts(text);
      atts = s.atts;
      if (mine) plainText(body, s.text); else mdRender(body, s.text);
    }
    b.append(msgHead(b, mine ? '你' : (name || 'Bot'), name, mine, ''), body);
    if (atts.length) b.append(attsRow(atts));
    return b;
  }
  function addBubble(bot, role, text) {
    var node = msgNode(bot.name, role, text);
    buildUI().log.append(node);
    scrollLog();
    return node;
  }
  function endBubble(bot) {
    if (!bot) return;
    var b = bot.bubble;
    bot.bubble = null;
    /* 流式输出时附件标记还是原文；整段结束后按正文渲染成附件卡片 */
    if (b && String(b.textContent || '').indexOf('[附件 ') >= 0) {
      var s = splitAtts(b.textContent);
      mdRender(b, s.text);
      if (s.atts.length && b.parentNode) b.parentNode.append(attsRow(s.atts));
    }
  }
  function appendAssistant(bot, text, delta) {
    if (delta) {
      if (!bot.bubble) bot.bubble = addBubble(bot, 'assistant', '').lastChild;
      bot.bubble.append(document.createTextNode(text));
      scrollLog();
      return;
    }
    if (bot.bubble && bot.bubble.textContent === text) { endBubble(bot); return; }   // 已流式输出过的整段，不重复
    endBubble(bot);
    addBubble(bot, 'assistant', text);
  }
  function summarize(input) {
    var i = input && typeof input === 'object' ? input : {};
    var pick = i.command !== undefined ? i.command : i.url !== undefined ? i.url : i.query !== undefined ? i.query :
      i.file_path !== undefined ? i.file_path : i.path !== undefined ? i.path : i.pattern !== undefined ? i.pattern : i.description;
    var s = pick === undefined || pick === null ? '' : (typeof pick === 'string' ? pick : JSON.stringify(pick));
    return clip(s.replace(/\s+/g, ' ').trim(), 100);
  }
  function toolCard(name, input) {
    var d = el('details', 'bwb-tool');
    var s = el('summary', 'bwb-tool-s');
    s.append(el('b', null, name || '工具'), el('span', 'bwb-tool-sum', summarize(input)));
    d.append(s, el('pre', 'bwb-pre', clip(pretty(input === undefined ? {} : input), SHOW_MAX)));
    return d;
  }
  function wrapTool(card) {
    var w = el('div', 'bwb-msg bwb-tool-wrap');
    w.append(card);
    return w;
  }
  function resultNode(data) {
    var r = el('div', 'bwb-tool-r' + (data && data.is_error ? ' bwb-err' : ''));
    r.append(el('span', 'bwb-muted', data && data.is_error ? '结果（错误）' : '结果'));
    var body = data && data.history
      ? '（历史记录不保存工具输出正文）'
      : clip(data && data.content !== undefined && data.content !== null ? String(data.content) : '', OUT_MAX);
    r.append(el('pre', 'bwb-pre', body));
    return r;
  }
  function addToolUse(bot, data) {
    var name = data && data.name ? String(data.name) : '工具';
    var card = toolCard(name, data ? data.input : undefined);
    if (data && data.id !== undefined && data.id !== null) bot.tools.set(String(data.id), card);
    buildUI().log.append(wrapTool(card));
    scrollLog();
  }
  function addToolResult(bot, data) {
    var id = data && data.tool_use_id !== undefined && data.tool_use_id !== null ? String(data.tool_use_id) : '';
    var card = id ? bot.tools.get(id) : null;
    var r = resultNode(data);
    if (card) card.append(r);
    else {
      var d = el('details', 'bwb-tool');
      var s = el('summary', 'bwb-tool-s');
      s.append(el('b', null, '工具结果'));
      d.append(s, r);
      buildUI().log.append(wrapTool(d));
    }
    scrollLog();
  }
  async function loadHistory(bot) {
    var ui = buildUI();
    ui.hist.textContent = '读取历史…';
    var rows, src = 'history';
    try {
      rows = await rt('/bots/' + enc(bot.card) + '/history?limit=50');
    } catch (e) {
      if (!isCur(bot)) return;
      if (e.status !== 404) { ui.hist.textContent = '历史读取失败：' + errText(e); return; }
      src = 'messages（R1 回退）';
      try { rows = await rt('/bots/' + enc(bot.card) + '/messages?limit=50'); }
      catch (e2) { if (isCur(bot)) ui.hist.textContent = '历史读取失败：' + errText(e2); return; }
    }
    if (!isCur(bot)) return;
    bot.histLoaded = true;
    var frag = document.createDocumentFragment();
    var tools = new Map();
    var n = 0;
    (Array.isArray(rows) ? rows : []).forEach(function (row) {
      if (!row || typeof row !== 'object') return;
      var meta = row.meta && typeof row.meta === 'object' ? row.meta : {};
      if (row.role === 'user' || row.role === 'assistant') {
        var hn = msgNode(bot.name, row.role, row.content);
        if (Array.isArray(meta.images) && meta.images.length) imgRow(hn, meta.images);
        frag.append(hn);
        n++;
      } else if (row.role === 'tool' && meta.phase === 'use') {
        var c = toolCard(String(meta.name || '工具'), meta.input);
        if (meta.tool_use_id) tools.set(String(meta.tool_use_id), c);
        frag.append(wrapTool(c));
        n++;
      } else if (row.role === 'tool' && meta.phase === 'result') {
        var res = resultNode({ is_error: meta.is_error === true, history: true });
        var tc = tools.get(String(meta.tool_use_id));
        if (tc) tc.append(res);
        else { var d = el('details', 'bwb-tool'); d.append(el('summary', 'bwb-tool-s'), res); d.firstChild.append(el('b', null, '工具结果')); frag.append(wrapTool(d)); }
        n++;
      }
    });
    var log = ui.log;
    log.insertBefore(frag, log.firstChild);   // 历史插在实时内容之前
    ui.hist.textContent = '历史 ' + n + ' 条（来源：' + src + '）';
    scrollLog();
  }

  async function sendMsg() {
    var bot = S.bot;
    if (!bot) return;
    var ui = buildUI();
    var text = ui.input.value.trim();
    var imgs = bot.imgs.slice();
    var files = pendingFilesOf('bot').slice();
    if (bot.sending) return;
    if (files.some(function (x) { return x.state === 'uploading'; })) { notice('附件上传中，请稍候再发送。', 'warn'); return; }
    var okFiles = files.filter(function (x) { return x.state === 'done'; });
    if (!text && !imgs.length && !okFiles.length) return;
    if (imgs.some(function (x) { return !x.data; })) { notice('图片还在读取，请稍候再发送。', 'warn'); return; }
    bot.sending = true;
    ui.send.disabled = true;
    endBubble(bot);
    var full = withAtts(text, okFiles);
    var node = addBubble(bot, 'user', full);   // 先显示，失败再撤回
    if (imgs.length) localImgRow(node, imgs);
    endBubble(bot);
    markSending(imgs, true);
    markSending(okFiles, true);
    var body = { content: full };
    if (imgs.length) body.images = imgs.map(function (x) { return { mime: x.mime, data: x.data }; });
    try {
      await rt('/bots/' + enc(bot.card) + '/messages', { method: 'POST', body: body });
      dropSent(bot.imgs, imgs);
      dropSent(bot.files, okFiles);
      if (isCur(bot)) { ui.input.value = ''; renderBThumbs(); }
      var bad = files.length - okFiles.length;
      if (bad > 0) notice(bad + ' 个附件上传失败，未随消息发送（可移除或重试）。', 'warn');
    } catch (e) {
      node.remove();
      markSending(imgs, false);
      markSending(okFiles, false);
      if (isCur(bot)) { ui.input.value = text; renderBThumbs(); notice('发送失败：' + errText(e), 'err'); }
    } finally {
      bot.sending = false;
      syncSend('bot');
    }
  }

  /* ---------- 设置 ---------- */
  async function loadSettings(bot) {
    if (bot.settingsLoading) return;
    bot.settingsLoading = true;
    setFormEnabled(false);
    setSetNote('读取设置…', '');
    try {
      var st = await rt('/bots/' + enc(bot.card) + '/settings');
      if (!isCur(bot)) return;
      fillSettings(bot, st && typeof st === 'object' ? st : {});
      bot.settingsLoaded = true;
      setFormEnabled(true);
    } catch (e) {
      if (!isCur(bot)) return;
      setSetNote(e.status === 404 ? '设置接口尚未就绪（HTTP 404，R2 待接入）。本页不做任何写入。' : '读取设置失败：' + errText(e), 'err');
    } finally {
      bot.settingsLoading = false;
    }
  }
  /* 网关 R2 契约（bot-runtime/src/settings.js）：GET 返回完整视图；PUT 只接受 preset/model/tool_profile，
   * 带 name/team（只读）会被 400 拒绝；resident 只接受 false；preset 上限 preset_max（默认 690 字）；
   * model 须匹配 ^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$。PUT 成功返回与 GET 同形的视图。 */
  var MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:\/-]{0,99}$/;
  var PRESET_MAX_DEFAULT = 690;
  function cpLen(s) { return Array.from(String(s)).length; }
  function fillSettings(bot, st) {
    var ui = buildUI();
    if (st.name !== undefined && st.name !== null) { bot.name = String(st.name); ui.title.textContent = bot.name; }
    if (st.team !== undefined && st.team !== null) { bot.teamId = String(st.team); }
    if (st.team_name) bot.team = String(st.team_name);
    ui.fName.value = bot.name;
    ui.fTeam.value = st.team_name ? String(st.team_name) : (bot.team || '未知');
    ui.fPreset.maxLength = typeof st.preset_max === 'number' ? st.preset_max : PRESET_MAX_DEFAULT;
    ui.fPreset.value = st.preset !== undefined && st.preset !== null ? String(st.preset) : '';
    ui.fModel.value = st.model !== undefined && st.model !== null ? String(st.model) : '';
    var tp = st.tool_profile !== undefined && st.tool_profile !== null ? String(st.tool_profile) : 'workspace';
    ui.toolRadios.forEach(function (r) { r.checked = r.value === tp; });
    ui.fResident.checked = false;   // 网关尚未开放常驻，固定为关
    var src = st.preset_source === 'user' ? '岗位说明：用户自定义' : st.preset_source === 'auto' ? '岗位说明：自动生成（尚未自定义）' : '岗位说明：暂无';
    setSetNote(src + (st.running ? '；会话运行中' : '；会话未运行，下次发送时启动'), '');
  }
  function collectSettings() {
    var ui = buildUI();
    var model = ui.fModel.value.trim();
    var preset = ui.fPreset.value;
    var max = ui.fPreset.maxLength > 0 ? ui.fPreset.maxLength : PRESET_MAX_DEFAULT;
    if (!model || !MODEL_RE.test(model)) return '模型名只允许字母、数字和 . _ : / -，1–100 字符（例如 gpt-6.1-sol）。';
    if (cpLen(preset.trim()) > max) return '岗位说明超过 ' + max + ' 字（网关上限）。';
    var checked = null;
    ui.toolRadios.forEach(function (r) { if (r.checked) checked = r; });
    return { preset: preset, model: model, tool_profile: checked ? checked.value : 'workspace' };
  }
  async function saveSettings(ev) {
    ev.preventDefault();
    var bot = S.bot;
    if (!bot) return;
    var body = collectSettings();
    if (typeof body === 'string') { setSetNote(body, 'err'); return; }
    setFormEnabled(false);
    try {
      var st = await rt('/bots/' + enc(bot.card) + '/settings', { method: 'PUT', body: body });
      if (!isCur(bot)) return;
      fillSettings(bot, st && typeof st === 'object' ? st : {});
      var restart = !!(st && st.running && st.restart_pending);
      setSetNote(restart ? '已保存。会话正在运行，预设或模型需重启会话后生效。' : '已保存。下一条消息生效（正在进行的回合不受影响）。', 'ok');
    } catch (e) {
      if (isCur(bot)) setSetNote('保存失败：' + errText(e), 'err');
    } finally {
      if (isCur(bot)) setFormEnabled(true);
    }
  }

  /* ---------- 知识库 ---------- */
  async function loadKnowledge() {
    var bot = S.bot;
    if (!bot) return;
    var ui = buildUI();
    kbNote('读取中…', '');
    var q = ui.kbQ.value.trim();
    try {
      var r = await rt('/bots/' + enc(bot.card) + '/knowledge?q=' + enc(q) + '&limit=50');
      if (!isCur(bot)) return;
      var items = Array.isArray(r) ? r : (r && (r.items || r.data || r.cards)) || [];
      bot.kbLoaded = true;
      renderKb(items);
      kbNote(items.length ? '' : '没有匹配的记忆卡片。', '');
    } catch (e) {
      if (!isCur(bot)) return;
      ui.kbList.replaceChildren();
      kbNote(e.status === 404 ? '知识库接口尚未就绪（HTTP 404，R2 待接入）。' : '读取知识库失败：' + errText(e), 'err');
    }
  }
  function renderKb(items) {
    var ui = buildUI();
    ui.kbList.replaceChildren();
    items.forEach(function (it) {
      if (!it || typeof it !== 'object') return;
      var content = it.content !== undefined && it.content !== null ? String(it.content) : '';
      var titleText = it.title ? String(it.title) : clip(content, 60);
      var li = el('li', 'bwb-li');
      var when = it.modified ? '更新 ' + fmtTime(it.modified) : '';
      var meta = [when, it.id !== undefined ? 'id ' + it.id : '', it.kind ? '类型 ' + it.kind : '',
        it.content_truncated ? '列表正文已截断：编辑前会读取完整正文' : ''].filter(Boolean).join('  ·  ');
      var del = btn('删除', 'bwb-btn bwb-danger', null);
      del.addEventListener('click', function () { armDelete(del, it); });
      li.append(
        el('b', null, titleText || '（无标题）'),
        el('div', 'bwb-muted', meta),
        el('pre', 'bwb-pre', clip(content, 1500)),
        el('div', 'bwb-acts', null)
      );
      li.lastChild.append(btn('编辑', 'bwb-btn', function () { openKbEditor(it); }), del);
      ui.kbList.append(li);
    });
  }
  function armDelete(b, it) {
    var bot = S.bot;
    if (!bot) return;
    if (b.dataset.armed !== '1') {
      b.dataset.armed = '1';
      b.textContent = '确认删除（进回收站）';
      clearTimeout(b._bwbT);
      b._bwbT = setTimeout(function () { b.dataset.armed = ''; b.textContent = '删除'; }, DEL_ARM_MS);
      return;
    }
    clearTimeout(b._bwbT);
    b.disabled = true;
    rt('/bots/' + enc(bot.card) + '/knowledge/' + enc(it.id), { method: 'DELETE' }).then(function (res) {
      if (!isCur(bot)) return;
      var msg = '已删除，进入回收站' + (res && res.trash_id ? '（trash_id ' + res.trash_id + '）' : '') + '。';
      loadKnowledge().then(function () { if (isCur(bot)) kbNote(msg, 'ok'); });   // 先刷新列表，再写提示，避免被清空
    }).catch(function (e) {
      if (isCur(bot)) kbNote('删除失败：' + errText(e), 'err');
      b.disabled = false; b.dataset.armed = ''; b.textContent = '删除';
    });
  }
  async function openKbEditor(it) {
    var bot = S.bot;
    var ui = buildUI();
    var full = it;
    if (bot && it && it.id !== undefined && it.id !== null && it.content_truncated) {
      // 列表里的正文被截断：先读完整正文，避免保存时把截断内容写回网关
      kbNote('读取完整正文…', '');
      try {
        full = await rt('/bots/' + enc(bot.card) + '/knowledge/' + enc(it.id));
      } catch (e) {
        if (isCur(bot)) kbNote('无法读取完整正文，已取消编辑（避免覆盖为截断内容）：' + errText(e), 'err');
        return;
      }
      if (!isCur(bot)) return;
      kbNote('', '');
    }
    ui.kbEd.hidden = false;
    ui.kbEdId = full && full.id !== undefined && full.id !== null ? full.id : null;
    ui.kbEdHead.textContent = ui.kbEdId === null ? '新增记忆卡片' : '编辑记忆卡片';
    ui.kbEdTitle.value = full && full.title ? String(full.title) : '';
    ui.kbEdBody.value = full && full.content !== undefined && full.content !== null ? String(full.content) : '';
    ui.kbEdBody.focus();
  }
  async function saveKb() {
    var bot = S.bot;
    if (!bot) return;
    var ui = buildUI();
    var title = ui.kbEdTitle.value.trim();
    var content = ui.kbEdBody.value.trim();
    if (!title) { kbNote('标题必填（网关要求，最多 60 字）。', 'err'); return; }
    if (Array.from(title).length > 60) { kbNote('标题最多 60 字（网关上限）。', 'err'); return; }
    if (!content) { kbNote('内容不能为空。', 'err'); return; }
    if (Array.from(content).length > 2000) { kbNote('内容最多 2000 字（网关上限）。', 'err'); return; }
    var payload = { title: title, content: content };
    ui.kbEdSave.disabled = true;
    try {
      if (ui.kbEdId === null) await rt('/bots/' + enc(bot.card) + '/knowledge', { method: 'POST', body: payload });
      else await rt('/bots/' + enc(bot.card) + '/knowledge/' + enc(ui.kbEdId), { method: 'PUT', body: payload });
      if (!isCur(bot)) return;
      ui.kbEd.hidden = true;
      loadKnowledge().then(function () { if (isCur(bot)) kbNote('已保存。', 'ok'); });
    } catch (e) {
      if (isCur(bot)) kbNote('保存失败：' + errText(e), 'err');
    } finally {
      ui.kbEdSave.disabled = false;
    }
  }

  /* ---------- 待审批 ---------- */
  function fullInput(a) {
    var i = a.input && typeof a.input === 'object' ? a.input : {};
    if (a.tool_name === 'Bash' && typeof i.command === 'string') return i.command;
    if (a.tool_name === 'WebFetch') {
      var s = typeof i.url === 'string' ? i.url : '';
      if (i.prompt) s += '\n\n提示词：' + String(i.prompt);
      return s || pretty(a.input);
    }
    if (a.tool_name === 'WebSearch' && typeof i.query === 'string') return i.query;
    return pretty(a.input);
  }
  function approvalItem(a) {
    var li = el('li', 'bwb-ap');
    var h = el('div', 'bwb-ap-h');
    h.append(el('b', null, nameOf(a.card_id)), el('span', 'bwb-chip', a.tool_name || '工具'), el('span', 'bwb-muted', fmtTime(a.created_at)));
    var no = btn('拒绝', 'bwb-btn bwb-danger');
    var ok = btn('批准', 'bwb-btn bwb-primary');
    var both = [no, ok];
    no.addEventListener('click', function () { decide(a, 'denied', both); });
    ok.addEventListener('click', function () { decide(a, 'approved', both); });
    var acts = el('div', 'bwb-acts');
    acts.append(no, ok);
    li.append(
      h,
      el('div', 'bwb-muted', 'Bot 身份卡：' + a.card_id),
      el('pre', 'bwb-pre bwb-cmd', clip(fullInput(a), SHOW_MAX)),
      el('div', 'bwb-muted', '工作目录：' + (a.cwd ? a.cwd : '（运行时未返回，请以运行时日志为准）')),
      acts
    );
    return li;
  }
  function apprNote(text, kind) {
    var ui = buildUI();
    ui.apprNote.textContent = text || '';
    ui.apprNote.className = 'bwb-note' + (kind ? ' bwb-' + kind : '');
  }
  function renderApprovals() {
    var ui = S.ui;
    if (!ui) return;
    var list = Array.from(S.approvals.values()).sort(function (x, y) { return String(x.created_at).localeCompare(String(y.created_at)); });
    var n = list.length;
    ui.badge.textContent = S.apprErr ? '待审批 —' : '待审批 ' + n;
    ui.badge.title = S.apprErr ? '运行时状态：' + S.apprErr : '';
    ui.badge.classList.toggle('bwb-err-state', !!S.apprErr);
    ui.badge.classList.toggle('bwb-hot', n > 0 && !S.apprErr);
    ui.apprTitle.textContent = '待审批（' + n + '）';
    if (ui.appr.hidden) return;
    ui.apprList.replaceChildren();
    list.forEach(function (a) { ui.apprList.append(approvalItem(a)); });
    if (!n) ui.apprList.append(el('li', 'bwb-empty', S.apprErr ? '运行时不可用，无法读取审批：' + S.apprErr : '当前没有待审批的命令或联网请求。'));
  }
  function addApproval(card, data) {
    if (!data || data.id === undefined || data.id === null) return;
    S.approvals.set(String(data.id), {
      id: String(data.id), card_id: card, tool_name: data.tool_name || '', input: data.input || {}, created_at: data.created_at || '', cwd: data.cwd || ''
    });
    renderApprovals();
  }
  function removeApproval(id) {
    S.approvals.delete(String(id));
    renderApprovals();
  }
  async function refreshApprovals() {
    try {
      await loadDirectory().catch(function () { /* 只影响名称显示 */ });
      var list = await rt('/approvals?status=pending');
      var arr = Array.isArray(list) ? list : [];
      S.approvals = new Map(arr.filter(function (a) { return a && a.id !== undefined && a.id !== null; }).map(function (a) { return [String(a.id), a]; }));
      S.apprErr = '';
    } catch (e) {
      S.apprErr = errText(e);
    }
    renderApprovals();
  }
  async function decide(a, decision, btns) {
    btns.forEach(function (b) { b.disabled = true; });
    try {
      await rt('/approvals/' + enc(a.id) + '/decide', { method: 'POST', body: { decision: decision } });
      S.approvals.delete(String(a.id));
      renderApprovals();
      apprNote(decision === 'approved' ? '已提交批准。' : '已提交拒绝。', 'ok');
    } catch (e) {
      btns.forEach(function (b) { b.disabled = false; });
      if (e.status === 404 || e.status === 409) { apprNote('该审批已被处理或不存在，已刷新列表。', 'warn'); refreshApprovals(); }
      else apprNote('审批失败：' + errText(e), 'err');
    }
  }
  function toggleAppr() {
    var ui = buildUI();
    var open = ui.appr.hidden;
    ui.appr.hidden = !open;
    ui.badge.setAttribute('aria-expanded', String(open));
    if (open) refreshApprovals();
    else renderApprovals();
  }

  /* ---------- 项目大会面板（B1）：已有大会列表 + 新建（团队整队 / 成员单选，上限 50） ---------- */
  function asmNote(text, kind) {
    var ui = buildUI();
    ui.asmNote.textContent = text || '';
    ui.asmNote.className = 'bwb-note' + (kind ? ' bwb-' + kind : '');
  }
  function teamMembers(tid) {
    var out = [];
    S.cardTeam.forEach(function (t, card) { if (t === tid) out.push({ card: card, name: nameOf(card) }); });
    return out.sort(function (a, b) { return a.name.localeCompare(b.name, 'zh'); });
  }
  function asmCards() {
    var set = new Set(S.asm.sel.cards);
    S.asm.sel.teams.forEach(function (tid) { teamMembers(tid).forEach(function (m) { set.add(m.card); }); });
    return set;
  }
  function renderAsmTeams() {
    var ui = buildUI(), st = S.asm;
    ui.asmTeams.replaceChildren();
    if (!S.teams.length) ui.asmTeams.append(el('li', 'bwb-empty', '还没有读到团队。'));
    S.teams.forEach(function (t) {
      var mem = teamMembers(t.id);
      var on = st.sel.teams.has(t.id);
      var li = el('li', 'bwb-tm');
      var h = el('div', 'bwb-tm-h');
      var cb = el('input'); cb.type = 'checkbox'; cb.checked = on;
      cb.addEventListener('change', function () {
        if (cb.checked) st.sel.teams.add(t.id); else st.sel.teams.delete(t.id);
        renderAsmTeams();
      });
      var lab = el('label', 'bwb-check');
      lab.append(cb, el('span', null, t.name + '（' + mem.length + ' 人）'));
      h.append(lab);
      var expanded = st.open.has(t.id);
      if (mem.length) {
        h.append(btn(expanded ? '收起' : '成员', 'bwb-btn', function () {
          if (expanded) st.open.delete(t.id); else st.open.add(t.id);
          renderAsmTeams();
        }));
      }
      li.append(h);
      if (mem.length && expanded) {
        var ul = el('ul', 'bwb-tm-mem');
        mem.forEach(function (m) {
          var mb = el('input'); mb.type = 'checkbox';
          mb.checked = on || st.sel.cards.has(m.card);
          mb.disabled = on;          // 整队已勾选时成员随队参加，不单独改
          mb.addEventListener('change', function () {
            if (mb.checked) st.sel.cards.add(m.card); else st.sel.cards.delete(m.card);
            renderAsmTeams();
          });
          var ml = el('label', 'bwb-check');
          ml.append(mb, el('span', null, m.name));
          var mli = el('li', null);
          mli.append(ml);
          ul.append(mli);
        });
        li.append(ul);
      }
      ui.asmTeams.append(li);
    });
    var n = asmCards().size;
    ui.asmCount.textContent = '已选 ' + n + ' 人（上限 ' + ASM_MAX + '）';
    ui.asmGo.disabled = n === 0 || n > ASM_MAX;
  }
  function renderAsmRooms(list) {
    var ui = buildUI();
    ui.asmRooms.replaceChildren();
    list.forEach(function (r) {
      var name = String(r.name !== undefined && r.name !== null ? r.name : r.id);
      var cnt = Array.isArray(r.members) ? r.members.length : 0;
      var li = el('li', 'bwb-li');
      var h = el('div', 'bwb-ap-h');
      h.append(el('b', null, name), el('span', 'bwb-muted', cnt + ' 人 · ' + (fmtTime(r.created_at) || '')));
      var acts = el('div', 'bwb-acts');
      acts.append(btn('打开对话', 'bwb-btn bwb-primary', function () { enterAsm(r); }));
      li.append(h, acts);
      ui.asmRooms.append(li);
    });
  }
  function enterAsm(r) {
    closeAsm();
    var name = r.name !== undefined && r.name !== null ? String(r.name) : String(r.id);
    openRoomView({ view: r, title: '项目大会 · ' + name });
  }
  function closeAsm() {
    var ui = buildUI();
    ui.asmP.hidden = true;
    ui.asmBtn.setAttribute('aria-expanded', 'false');
    ui.asmRecBtn.setAttribute('aria-expanded', 'false');
    ui.asmTmpBtn.setAttribute('aria-expanded', 'false');
  }
  /* which: 'new' = 新建项目大会；'rec' = 大会记录（开过的大会，点进去看历史并接着聊） */
  function toggleAsm(which) {
    var ui = buildUI();
    var want = which === 'rec' ? 'rec' : which === 'tmp' ? 'tmp' : 'new';
    if (!ui.asmP.hidden && S.asm.view === want) { closeAsm(); return; }
    S.asm.view = want;
    ui.asmHead.textContent = want === 'rec' ? '大会记录' : want === 'tmp' ? '新建临时讨论组' : '项目大会';
    ui.asmNewLbl.textContent = want === 'tmp'
      ? '临时讨论组：选团队或成员，3 小时没动静自动清理，可在左下角打勾长期保留'
      : '新建项目大会（团队整队勾选，或展开后单独勾成员）';
    ui.asmName.placeholder = want === 'tmp' ? '讨论组名字（必填，最多 40 字）' : '会议名（必填，最多 40 字）';
    ui.asmGo.textContent = want === 'tmp' ? '拉起讨论' : '开会';
    ui.asmNewParts.forEach(function (n) { n.hidden = want === 'rec'; });
    ui.asmRecParts.forEach(function (n) { n.hidden = want !== 'rec'; });
    ui.asmP.hidden = false;
    ui.asmBtn.setAttribute('aria-expanded', String(want === 'new'));
    ui.asmTmpBtn.setAttribute('aria-expanded', String(want === 'tmp'));
    ui.asmRecBtn.setAttribute('aria-expanded', String(want === 'rec'));
    refreshAsm();
  }
  async function refreshAsm() {
    var ui = buildUI();
    asmNote('', '');
    ui.asmRoomsNote.className = 'bwb-note';
    ui.asmRoomsNote.textContent = '读取中…';
    var dir = loadDirectory().then(function () { renderAsmTeams(); }, function (e) {
      renderAsmTeams();
      asmNote('团队列表读取失败：' + errText(e), 'err');
    });
    try {
      var r = await rt('/rooms');
      var arr = (Array.isArray(r) ? r : (r && r.rooms) || []).filter(function (x) { return x && x.assembly === true; });
      arr.reverse();   // 最近开的排最前
      renderAsmRooms(arr);
      ui.asmRoomsNote.textContent = arr.length ? '' : '还没有开过项目大会。点右下角「项目大会」新建。';
    } catch (e) {
      renderAsmRooms([]);
      ui.asmRoomsNote.className = 'bwb-note bwb-err';
      ui.asmRoomsNote.textContent = '大会列表读取失败：' + errText(e);
    }
    await dir;
  }
  async function createAsm() {
    var ui = buildUI(), st = S.asm;
    var name = ui.asmName.value.trim();
    if (!name) { asmNote('请填写会议名。', 'err'); return; }
    if (name.length > 40) { asmNote('会议名最多 40 字。', 'err'); return; }
    var n = asmCards().size;
    if (!n) { asmNote('请至少勾选一个团队或一位成员。', 'err'); return; }
    if (n > ASM_MAX) { asmNote('参会人数 ' + n + ' 超过上限 ' + ASM_MAX + '，请取消部分勾选。', 'err'); return; }
    ui.asmGo.disabled = true;
    asmNote('正在创建…', '');
    try {
      var tmp = st.view === 'tmp';
      var view = await rt('/rooms', { method: 'POST', body: tmp
        ? { name: name, teams: Array.from(st.sel.teams), members: Array.from(st.sel.cards), temp: true }
        : { name: name, teams: Array.from(st.sel.teams), members: Array.from(st.sel.cards), assembly: true } });
      if (!view || view.id === undefined || view.id === null) throw new Error('运行时未返回房间');
      ui.asmName.value = '';
      st.sel.teams.clear(); st.sel.cards.clear(); st.open.clear();
      asmNote('', '');
      closeAsm();
      openRoomView({ view: view, title: tmp ? '临时讨论 · ' + name : '项目大会 · ' + name });
      if (tmp && typeof loadTemp === 'function') loadTemp();
    } catch (e) {
      asmNote('开会失败：' + errText(e), 'err');
    } finally {
      ui.asmGo.disabled = false;
      renderAsmTeams();
    }
  }

  /* ---------- 临时会议室（左下角列表 + 群聊抽屉标题区；GET /rooms?temp=1；PUT /rooms/:id/pin） ---------- */
  /* 只在 Bot 集群页面可见且页面未隐藏时拉取；列表与抽屉共用 S.temp.byId 里的同一份房间对象 */
  function tempActive() {
    var v = document.getElementById('view-bots');
    return !document.hidden && !!v && v.classList.contains('active');
  }
  function readCollapsed() {
    try { return localStorage.getItem(TEMP_LS) === '1'; } catch (e) { return false; }
  }
  function toggleTempCollapsed() {
    S.temp.collapsed = !S.temp.collapsed;
    try { localStorage.setItem(TEMP_LS, S.temp.collapsed ? '1' : '0'); } catch (e) { /* 隐私模式下只在本次生效 */ }
    renderTemp(false);
  }
  /* 剩余时间：已保留 / 已过期 / 不足 1 小时 / 1 小时以上（expires_at 由后端给出） */
  function tempLeftText(t, now) {
    if (t.pinned) return '已保留';
    if (!t.expires_at) return '';
    var ms = Date.parse(String(t.expires_at)) - (now || Date.now());
    if (isNaN(ms)) return '';
    if (ms <= 0) return '即将清理';
    var min = Math.max(1, Math.floor(ms / 60000));
    if (min < 60) return '还剩 ' + min + ' 分';
    return '还剩 ' + Math.floor(min / 60) + ' 小时 ' + (min % 60) + ' 分自动清理';
  }
  function tempMetaText(t, now) {
    var n = Array.isArray(t.members) ? t.members.length : (Number(t.member_count) || 0);
    var left = tempLeftText(t, now);
    return n + ' 人' + (left ? ' · ' + left : '');
  }
  function tempList() { return S.temp.rooms; }
  /* 只有内容真的变了才重建列表，避免 15 秒一次的拉取把滚动位置打回顶部 */
  function tempSig(list) {
    return list.map(function (r) {
      var k = String(r.id);
      return [k, r.name, Array.isArray(r.members) ? r.members.length : 0, r.pinned ? 1 : 0, r.expires_at || '',
        S.temp.busy.has(k) ? 1 : 0, S.temp.hi.has(k) ? 1 : 0].join('|');
    }).join('\n');
  }
  /* 抽屉当前打开的房间是否是临时会议室：优先取列表里的最新对象，列表里没有时用打开时的快照 */
  function curTempRoom() {
    var r = S.room;
    if (!r || r.id === null || r.id === undefined) return null;
    var t = S.temp.byId.get(String(r.id));
    if (t) return t;
    return r.tempSnap && r.tempSnap.temp === true ? r.tempSnap : null;
  }
  function renderRoomTemp() {
    var ui = S.ui;
    if (!ui) return;
    var t = curTempRoom();
    ui.roomTempBox.hidden = !t;
    if (!t) return;
    ui.roomPin.setAttribute('aria-pressed', String(!!t.pinned));
    ui.roomPin.title = t.pinned ? '已保留，点击取消' : '点击保留，不再自动清理';
    ui.roomPin.setAttribute('aria-label', ui.roomPin.title);
    ui.roomPin.disabled = S.temp.busy.has(String(S.room.id));
    ui.roomTempLeft.textContent = tempLeftText(t);
    ui.roomTempFlash.textContent = S.temp.flash || '';
    ui.roomTempFlash.hidden = !S.temp.flash;
  }
  function tempItem(r) {
    var key = String(r.id);
    var li = el('li', 'bwb-temp-it');
    li.dataset.id = key;
    if (S.temp.hi.has(key)) li.classList.add('bwb-temp-hi');
    var open = el('button', 'bwb-temp-open'); open.type = 'button';
    var nm = el('span', 'bwb-temp-name', r.name !== undefined && r.name !== null ? r.name : key);
    nm.title = nm.textContent;
    var mt = el('span', 'bwb-temp-meta', tempMetaText(r));
    mt.dataset.role = 'meta';
    open.append(nm, mt);
    open.addEventListener('click', function () { openTemp(key); });
    var pin = el('button', 'bwb-temp-pin', '✓'); pin.type = 'button';
    pin.title = r.pinned ? '已保留，点击取消' : '点击保留，不再自动清理';
    pin.setAttribute('aria-label', pin.title);
    pin.setAttribute('aria-pressed', String(!!r.pinned));
    pin.disabled = S.temp.busy.has(key);
    pin.addEventListener('click', function () { togglePin(key); });
    li.append(open, pin);
    return li;
  }
  function renderTemp(force) {
    var ui = S.ui;
    if (!ui) return;
    var list = tempList();
    var show = tempActive() && !S.temp.na && list.length > 0;
    ui.temp.hidden = !show;
    if (show) {
      ui.tempCount.textContent = '临时会议室 ' + list.length;
      ui.tempArrow.textContent = S.temp.collapsed ? '▸' : '▾';
      ui.tempHead.setAttribute('aria-expanded', String(!S.temp.collapsed));
      ui.tempBody.hidden = S.temp.collapsed;
      ui.tempErr.textContent = S.temp.flash || '';
      ui.tempErr.hidden = !S.temp.flash;
      var sig = tempSig(list);
      if (force || sig !== S.temp.sig) {
        S.temp.sig = sig;
        ui.tempUl.replaceChildren();
        list.forEach(function (r) { ui.tempUl.append(tempItem(r)); });
      }
    }
    renderRoomTemp();
  }
  /* 每分钟只改剩余时间文字，不重建列表 */
  function renderTempTimes() {
    var ui = S.ui;
    if (!ui) return;
    if (!ui.temp.hidden) {
      var now = Date.now();
      ui.tempUl.querySelectorAll('li.bwb-temp-it').forEach(function (li) {
        var r = S.temp.byId.get(li.dataset.id);
        var mt = li.querySelector('[data-role="meta"]');
        if (r && mt) mt.textContent = tempMetaText(r, now);
      });
    }
    renderRoomTemp();
  }
  function setTempFlash(msg) {
    S.temp.flash = msg || '';
    clearTimeout(S.temp.flashT);
    if (msg) S.temp.flashT = setTimeout(function () { S.temp.flash = ''; renderTemp(false); }, TEMP_FLASH_MS);
    renderTemp(false);
  }
  function flashNewTemp(k) {
    S.temp.hi.add(k);
    setTimeout(function () { S.temp.hi.delete(k); renderTemp(false); }, TEMP_HI_MS);
  }
  async function loadTemp() {
    var seq = ++S.temp.seq;
    var r;
    try {
      r = await rt('/rooms?temp=1');
    } catch (e) {
      if (seq !== S.temp.seq) return;
      if (e && e.status === 404) { S.temp.na = true; renderTemp(false); }   // 老后端没有这个接口：整块隐藏，不报错
      return;
    }
    if (seq !== S.temp.seq) return;
    S.temp.na = false;
    var arr = (Array.isArray(r) ? r : (r && r.rooms) || []).filter(function (x) { return x && x.id !== undefined && x.id !== null; });
    var ids = new Set(arr.map(function (x) { return String(x.id); }));
    if (S.temp.primed) ids.forEach(function (k) { if (!S.temp.prev.has(k)) flashNewTemp(k); });   // 页面打开后新出现的，短暂高亮一次
    S.temp.primed = true;
    S.temp.prev = ids;
    S.temp.rooms = arr;
    S.temp.byId = new Map(arr.map(function (x) { return [String(x.id), x]; }));
    renderTemp(false);
  }
  function openTemp(id) {
    var r = S.temp.byId.get(String(id));
    if (!r) return;
    openRoomView({ view: r, title: String(r.name !== undefined && r.name !== null ? r.name : r.id) });
  }
  /* 保留 / 取消保留：列表与抽屉共用同一个按钮状态；请求中禁用，失败 3 秒的小字提示 */
  function togglePin(id) {
    var key = String(id);
    if (S.temp.busy.has(key)) return;
    var cur = S.temp.byId.get(key) || (S.room && String(S.room.id) === key ? S.room.tempSnap : null);
    if (!cur) return;
    var next = !cur.pinned;
    S.temp.busy.set(key, true);
    renderTemp(false);
    rt('/rooms/' + enc(key) + '/pin', { method: 'PUT', body: { pinned: next } }).then(function (view) {
      var v = view && typeof view === 'object' ? view : null;
      var tgt = S.temp.byId.get(key) || (S.room && String(S.room.id) === key ? S.room.tempSnap : null);
      if (tgt) {
        tgt.pinned = v && typeof v.pinned === 'boolean' ? v.pinned : next;
        if (v && 'expires_at' in v) tgt.expires_at = v.expires_at;
      }
      S.temp.busy.delete(key);
      renderTemp(false);
      loadTemp();
    }, function (e) {
      S.temp.busy.delete(key);
      setTempFlash('保留操作失败：' + errText(e));
      loadTemp();
    });
  }

  /* ---------- 启动 ---------- */
  function init() {
    buildUI();
    loadSkills();   // 技能名高亮要用
    var host = document.getElementById('view-bots') || document.body;
    new MutationObserver(onSelectionMutate).observe(host, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });
    document.addEventListener('pointerdown', function () { S.userActed = true; }, true);
    document.addEventListener('keydown', function () { S.userActed = true; }, true);
    document.addEventListener('click', onDocClick, true);
    S.pollTimer = setInterval(function () { if (!document.hidden) refreshApprovals(); }, POLL_MS);
    /* 临时会议室：15 秒拉列表，60 秒刷新剩余时间；不在 Bot 集群页或页面隐藏时不拉 */
    S.tempTimer = setInterval(function () { if (tempActive()) loadTemp(); }, TEMP_POLL_MS);
    S.tempTick = setInterval(function () { if (tempActive()) renderTempTimes(); }, TEMP_TICK_MS);
    document.addEventListener('visibilitychange', function () { if (tempActive()) loadTemp(); else renderTemp(false); });
    var vb = document.getElementById('view-bots');
    if (vb) new MutationObserver(function () { renderTemp(false); if (tempActive()) loadTemp(); }).observe(vb, { attributes: true, attributeFilter: ['class'] });
    renderTemp(false);
    if (tempActive()) loadTemp();
    refreshApprovals();
    onSelectionMutate();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  window.BotWorkbench = {
    openBot: openBot,
    openRoom: openRoom,
    closeBot: closeBotDrawer,
    refreshApprovals: refreshApprovals,
    snapshot: function () {
      return {
        card: S.bot ? S.bot.card : null, state: S.bot ? S.bot.state : null,
        streaming: !!(S.bot && S.bot.ctrl), approvals: S.approvals.size, drawerOpen: !!(S.ui && !S.ui.drawer.hidden)
      };
    }
  };
})();
