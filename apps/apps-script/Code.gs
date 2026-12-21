/**
 * AI Project Hub scheduler. Runs the recurrence (and optionally reconcile) job once a day.
 *
 * Script properties (Project Settings > Script properties):
 *   HUB_BASE_URL            https origin of the Hub API, e.g. https://hub.example.org
 *   HUB_WORKSPACE_ID        workspace UUID
 *   HUB_TIMEZONE            workspace IANA timezone, e.g. Asia/Tokyo
 *   HUB_KEY_RECURRENCE      output of `scripts/job_key.py <workspace> recurrence`
 *   HUB_KEY_RECONCILE       optional, output of `scripts/job_key.py <workspace> reconcile`
 *
 * The run_id is the local date, so a retried or duplicated trigger on the same day
 * returns the first result instead of creating tasks twice.
 */

function runDailyJobs() {
  const props = PropertiesService.getScriptProperties();
  const timezone = props.getProperty('HUB_TIMEZONE') || 'Asia/Tokyo';
  const today = Utilities.formatDate(new Date(), timezone, 'yyyy-MM-dd');
  callJob_('recurrence', props.getProperty('HUB_KEY_RECURRENCE'), today, today);
  const reconcileKey = props.getProperty('HUB_KEY_RECONCILE');
  if (reconcileKey) {
    callJob_('reconcile', reconcileKey, today, null);
  }
}

function callJob_(kind, key, runId, targetDate) {
  const props = PropertiesService.getScriptProperties();
  const base = props.getProperty('HUB_BASE_URL');
  const workspace = props.getProperty('HUB_WORKSPACE_ID');
  if (!base || !workspace || !key) {
    throw new Error('Script properties are incomplete');
  }
  const payload = {workspace_id: workspace, run_id: runId};
  if (targetDate) payload.target_date = targetDate;
  const body = JSON.stringify(payload);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const mac = Utilities.computeHmacSha256Signature(timestamp + '.' + body, key, Utilities.Charset.UTF_8);
  const signature = mac.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
  // Retry only transient failures; the run_id makes retries safe.
  for (let attempt = 0; attempt < 3; attempt++) {
    const response = UrlFetchApp.fetch(base.replace(/\/$/, '') + '/api/v1/internal/jobs/' + kind, {
      method: 'post',
      contentType: 'application/json',
      payload: body,
      headers: {'X-Hub-Timestamp': timestamp, 'X-Hub-Signature': signature},
      muteHttpExceptions: true,
      followRedirects: false,
    });
    const code = response.getResponseCode();
    if (code === 200) {
      const result = JSON.parse(response.getContentText()).data;
      console.log(kind + ' ok: ' + JSON.stringify(summary_(kind, result)));
      return result;
    }
    if (code !== 429 && code !== 503) {
      throw new Error(kind + ' failed with HTTP ' + code);
    }
    Utilities.sleep(2000 * (attempt + 1));
  }
  throw new Error(kind + ' did not succeed after retries');
}

function summary_(kind, result) {
  return kind === 'recurrence'
    ? {created: result.created_task_ids.length, skipped: result.skipped.length}
    : {findings: result.findings.length, new_conflicts: result.new_conflicts.length};
}

/** Run once from the editor to install the daily trigger. */
function installTrigger() {
  ScriptApp.getProjectTriggers()
    .filter(function (t) { return t.getHandlerFunction() === 'runDailyJobs'; })
    .forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('runDailyJobs').timeBased().everyDays(1).atHour(5).create();
}
