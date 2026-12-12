// Install as api/worker-rankings.js in the influm.app Vercel project.
const PROJECT = 'aiseadvdcyzvbiqsfxzu';
module.exports = async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'GET') return res.status(405).json({error:'method'});
  if (process.env.YOUTUBE_ANALYTICS_APPROVED !== 'true') {
    return res.status(503).json({status:'analytics_approval_pending'});
  }
  const secret = process.env.INFLUM_RANKINGS_SERVER_KEY;
  if (!secret) return res.status(503).json({status:'server_credentials_missing'});
  const n = Number(req.query.limit ?? 50), o = Number(req.query.offset ?? 0);
  if (!Number.isInteger(n) || n < 1 || n > 100 || !Number.isInteger(o) || o < 0 || o > 1000) {
    return res.status(400).json({error:'pagination'});
  }
  try {
    const upstream = await fetch('https://' + PROJECT + '.supabase.co/rest/v1/rpc/influm_worker_rankings', {
      method:'POST',
      headers:{apikey:secret,Authorization:'Bearer '+secret,'Content-Type':'application/json'},
      body:JSON.stringify({p_limit:n,p_offset:o}),
      signal:AbortSignal.timeout(10000)
    });
    if (!upstream.ok) return res.status(502).json({error:'ranking_backend_unavailable'});
    const payload = await upstream.json();
    if (payload.scope !== 'collected_sample' || !Array.isArray(payload.rows)) {
      return res.status(502).json({error:'invalid_ranking_payload'});
    }
    return res.status(200).json(payload);
  } catch {
    return res.status(502).json({error:'ranking_backend_unavailable'});
  }
};
