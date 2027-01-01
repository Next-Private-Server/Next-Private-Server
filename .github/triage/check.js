const MARK = '<!-- nps-check -->';
const LABEL = 'needs-info';
const FILLER = /\b(idk|idc|none|help( me)?|pls|plz|please|fix|it|is|my|the|this|game|app|not|no|does not|doesn'?t|don'?t|work(ing|s)?|bug(ged)?|broken|same|just)\b|[\s.!?,]+/gi;

function answers(body) {
  const out = {};
  for (const part of (body || '').replace(/\r/g, '').split(/^### /m).slice(1)) {
    const [head, ...rest] = part.split('\n');
    const value = rest.join('\n').trim();
    out[head.trim()] = value === '_No response_' ? '' : value;
  }
  return out;
}

function number(text) {
  const match = /(\d+)(?:\.(\d+))?/.exec(text || '');
  return match ? Number(match[1]) * 1000 + Number(match[2] || 0) : null;
}

function review(issue, latest) {
  const found = answers(issue.body);
  const isIdea = 'What should be added?' in found;
  if (isIdea) return [];
  if (!('What happened?' in found)) {
    return [
      'What device are you on (model) and which system version?',
      'Which NPS version is written at the top of the launcher?',
      'What did you do, step by step, before it broke?',
      'What exactly do you see? Copy the error message or add a screenshot.',
    ];
  }
  const vague = (text, min) => (text || '').replace(FILLER, '').length < min;
  const asks = [];
  if (vague(found['Device model'], 2)) asks.push('What is your **device model**? On a phone: Settings, About phone.');
  if (!/\d/.test(found['System version'] || '')) asks.push('Which **system version** is it, with the number? For example Android 14.');
  const version = number(found['NPS version']);
  if (version === null) asks.push('Which **NPS version** is written at the top of the launcher?');
  if (vague(found['What did you do before it broke?'], 8)) asks.push('**What did you do** before it broke? Which island, monster and button?');
  if (vague(found['What happened?'], 8)) asks.push('**What exactly happens?** Does the game close, freeze or show a message? Add a screenshot if you can.');
  const newest = number(latest);
  if (found['Which game?'] === 'My Singing Monsters' && version !== null && newest !== null && version < newest) {
    asks.push(`You wrote an old version. **Update to ${latest}** from [Releases](https://github.com/Next-Private-Server/Next-Private-Server/releases/latest) and tell us if it still happens.`);
  }
  return asks;
}

const STEPS = {
  en: [
    'Open the launcher and tap the 3 lines at the top left.',
    'Scroll down, tap "Dev Mode: OFF", then "Enable anyway".',
    'Make the bug happen again.',
    'Open the 3 lines again and tap "Server logs".',
    'Scroll **all the way down**, take a screenshot and send it here.',
  ],
  ru: [
    'Откройте лаунчер и нажмите на 3 полоски слева вверху.',
    'Пролистайте вниз, нажмите «Dev Mode: OFF», затем «Всё равно включить».',
    'Повторите ошибку ещё раз.',
    'Снова откройте 3 полоски и нажмите «Server logs».',
    'Пролистайте **в самый низ**, сделайте скриншот и отправьте сюда.',
  ],
};

function logSteps(body) {
  const list = (steps) => steps.map((step, i) => `${i + 1}. ${step}`).join('\n');
  const russian = /[а-яё]/i.test(body) ? `\n\n${list(STEPS.ru)}` : '';
  return `**Send us the server logs:**\n\n${list(STEPS.en)}${russian}`;
}

function needsLogs(body) {
  const found = answers(body);
  if ('What should be added?' in found) return false;
  if (found['What are you playing on?'] === 'iPhone or iPad') return false;
  if (found['Where does it go wrong?'] === 'Installing the launcher') return false;
  return !found['Server logs'];
}

function comment(asks, logs = '') {
  return `${MARK}\nHi! This is an automatic reply. We need a bit more before we can look at this:\n\n${asks
    .map((ask) => `- ${ask}`)
    .join('\n')}${logs ? `\n\n${logs}` : ''}\n\nAnswer in a comment below, or edit your first message.`;
}

async function run({ github, context, core }) {
  const repo = context.repo;
  const dispatch = context.eventName === 'workflow_dispatch';
  const dry = dispatch && String(context.payload.inputs.dry_run) !== 'false';
  const issue_number = dispatch ? Number(context.payload.inputs.number) : context.payload.issue.number;
  const { data: issue } = await github.rest.issues.get({ ...repo, issue_number });
  core.setOutput('number', issue_number);
  core.setOutput('dry', dry);

  if (issue.pull_request || issue.state !== 'open') return;
  if (!dispatch && ['OWNER', 'MEMBER', 'COLLABORATOR'].includes(issue.author_association)) return;

  const waiting = issue.labels.some((label) => label.name === LABEL);
  const unlabel = () => github.rest.issues.removeLabel({ ...repo, issue_number, name: LABEL });

  if (context.eventName === 'issue_comment') {
    const answered = context.payload.comment.user.login === issue.user.login;
    if (answered && waiting && !dry) await unlabel();
    return;
  }

  let latest = '';
  try {
    latest = (await github.rest.repos.getLatestRelease(repo)).data.tag_name;
  } catch (error) {
    core.warning(`No latest release: ${error.message}`);
  }
  const asks = review(issue, latest);
  const logs = needsLogs(issue.body || '') ? logSteps(issue.body || '') : '';
  const missing = asks.length || logs;
  const reply = comment(asks.length ? asks : ['The server logs, see below.'], logs);
  core.info(missing ? reply : 'Nothing missing.');
  core.setOutput('copilot', dispatch || context.payload.action === 'opened');
  core.setOutput('asked', asks.join('\n'));
  if (dry) return;

  if (!missing) {
    if (waiting) await unlabel();
    return;
  }
  const comments = await github.paginate(github.rest.issues.listComments, { ...repo, issue_number });
  if (comments.some((c) => c.user.type === 'Bot' && c.body.includes(MARK))) return;
  await github.rest.issues.addLabels({ ...repo, issue_number, labels: [LABEL] });
  await github.rest.issues.createComment({ ...repo, issue_number, body: reply });
}

module.exports = { run, review, comment, answers, needsLogs, logSteps };
