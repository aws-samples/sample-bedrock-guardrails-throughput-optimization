# Optimize Amazon Bedrock Guardrails for high-throughput workloads

This repository holds the code for the post below. [`guardrail_optimizer.py`](guardrail_optimizer.py) has helpers for three ways to use less of your Amazon Bedrock Guardrails quota: content block batching, result caching, and selective application. [`text_unit_pacer.py`](text_unit_pacer.py) paces text units per policy and tells the three kinds of `ThrottlingException` apart. [`test_batch.py`](test_batch.py) checks the batching behavior against a live guardrail, so you can see the numbers for yourself. [`results/`](results/) holds the raw data from the throttling measurements in the post.

## Quick start

You need Python 3.9 or later, an AWS account with Amazon Bedrock access, and credentials in your shell that allow `bedrock:CreateGuardrail`, `bedrock:DeleteGuardrail`, and `bedrock:ApplyGuardrail`.

```bash
git clone https://github.com/aws-samples/sample-bedrock-guardrails-throughput-optimization
cd sample-bedrock-guardrails-throughput-optimization
python3 -m pip install -r requirements.txt
export AWS_PROFILE=your-profile   # replace with a profile that has Bedrock access

python3 setup_guardrail.py                        # creates a test guardrail and prints its ID
python3 test_batch.py --guardrail-id <id>         # runs four checks and writes a results JSON file
python3 delete_guardrail.py --guardrail-id <id>   # deletes the test guardrail
```

On Windows, set the profile with `set AWS_PROFILE=your-profile` in Command Prompt or `$env:AWS_PROFILE="your-profile"` in PowerShell. Replace `<id>` with the ID that `setup_guardrail.py` prints.

All three scripts default to us-east-1. To use another Region, pass the same `--region` value to all three.

When the test run finishes, it prints a summary like this and saves the full results to `batch-test-results-<timestamp>.json`:

```
    H1: Batched call = 1 request for N blocks         ✅ CONFIRMED
    H2: Batched text units ≤ single (per-call rounding) ✅ CONFIRMED
    H3: Violation in a batch is detected (aggregated)  ✅ CONFIRMED
    H4: Rate-limited batching ran without throttle     ✅ CONFIRMED

    Total ApplyGuardrail invocations this run: 11
```

## What's in the repo

| File | What it does |
|------|--------------|
| [`guardrail_optimizer.py`](guardrail_optimizer.py) | The reusable helpers: `apply_guardrail_batched`, the `GuardrailCache` class with `apply_with_cache`, `apply_selective`, and `total_text_units` for reading per-policy usage. |
| [`text_unit_pacer.py`](text_unit_pacer.py) | `TextUnitPacer` (one token bucket per policy), `text_units_for` (text-unit estimate per call) and `classify_throttle` (which limit a throttle message names). Standard library only. |
| [`test_guardrail_optimizer.py`](test_guardrail_optimizer.py), [`test_text_unit_pacer.py`](test_text_unit_pacer.py) | Offline unit tests. No AWS calls. Run with `python3 -m pytest test_guardrail_optimizer.py test_text_unit_pacer.py`. |
| [`test_batch.py`](test_batch.py) | Runs four checks against a live guardrail: call reduction, text unit accounting, detection inside a batch, and paced batching. |
| [`setup_guardrail.py`](setup_guardrail.py) | Creates a test guardrail with the content filters the checks expect. |
| [`delete_guardrail.py`](delete_guardrail.py) | Deletes the test guardrail. |
| [`batch-test-results-20260812-182047.json`](batch-test-results-20260812-182047.json) | The August 2026 batching run (M0 in the post). |
| [`results/`](results/) | Raw results of the December 2026 throttling tests (M1 to M10 in the post). Every call is recorded with its send time, status, full error message, latency and reported text units. The account ID is replaced with `<account-id>`. |
| [`analysis/`](analysis/) | `model_e16.py` and `read_e20.py` recompute the debt-model figures in the post from `results/`. `cw_metrics.py` reads the CloudWatch metrics (M7). |
| [`requirements.txt`](requirements.txt) | Pinned `boto3` and `botocore` versions. |

## Cost

A test run makes 11 `ApplyGuardrail` calls and uses about 85 text units. Guardrails are billed per text unit, so a run costs a few cents at most. See [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) for current rates. The test guardrail costs nothing while idle, but it counts against your account's guardrail quota, so delete it when you're done.

In production, the cost of Guardrails scales with the text you evaluate. Every text unit you remove with caching or selective application lowers your bill as well as your quota use. Batching mostly saves calls, not text units, so it does little for cost.

## Known limitations

- `GuardrailCache` keeps entries in process memory. A gateway with more than one instance needs a shared store such as Amazon ElastiCache.
- The batching numbers come from one run in us-east-1 against a guardrail that uses content filters only. Guardrails with more policy types use more text units per call.
- The throttling measurements come from one AWS test account on two days, Classic tier, denied topics and content filters, mostly in us-east-1. AWS doesn't document the burst behavior they show. The post lists the full limits.
- `TextUnitPacer` sees one process. Gateways with several instances need to split the quota between them or share the bucket.
- The multi-block text-unit rule in `text_units_for` (characters // 1,000 + 1) is observed, not documented.

---

# Optimize Amazon Bedrock Guardrails for high-throughput workloads

by Guruprasad Seeryada | AWS Enterprise Support

**Categories**: Amazon Bedrock, Amazon Bedrock Guardrails, Best Practices, Generative AI, Intermediate (200)

## Summary

- Amazon Bedrock Guardrails limits `ApplyGuardrail` by requests per second and, separately for each policy type in your guardrail, by text units per second, burst and maximum input size [S1].
- In our tests, a 10-second burst of large calls was accepted at up to 28 times a policy's quota. Later calls on that policy were then throttled, small ones included, for about 5 minutes [M4].
- The block lasted about as long as it took the quota to pay back the excess text units at the sustained rate, plus 6 to 45 seconds [M4, M6, M8].
- Sustained overload behaved differently. Large calls paced at 120% of the quota for 5 minutes, 130% with small calls added, were held to 92% of it, and throttling stopped 21 seconds after the load ended [M10].
- The fixes in this post work in two directions. Pacing, backoff and tier choice keep you from building that debt. Batching, caching and selective application lower how much quota each request needs. `InvokeGuardrailChecks` moves some checks to a quota counted in requests instead of text units.
- Our December measurements come from one AWS test account, on two days, mostly in us-east-1. We repeated the denied topic burst in us-west-2 and saw the same behavior. AWS doesn't document it. Treat it as observed.

## The problem

Say you run a central AI gateway for your company. Every prompt and every model response passes through it, and all of it goes through [Amazon Bedrock Guardrails](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails.html). That works in a proof of concept. Then traffic grows, a few users paste long documents at the same moment, and your gateway starts getting `ThrottlingException` on calls that carry one sentence.

This post explains how the quotas work, what we saw when we pushed them, and which techniques keep a gateway inside them. The code is in the [companion repository](https://github.com/aws-samples/sample-bedrock-guardrails-throughput-optimization).

## How Guardrails quotas work

`ApplyGuardrail` has a requests-per-second quota of 100 and a request burst of 100 in us-east-1 by default [S1]. These count API calls.

Text is limited separately for each policy type: content filters, denied topics, word filters, sensitive information filters and contextual grounding. Each policy type has three quotas of its own [S1]:

- **Text units per second**, the sustained rate.
- **Burst**, the most text units it takes in a short spike.
- **Maximum input size**, the largest single request it accepts, in text units.

A text unit is up to 1,000 characters. A 5,600-character request counts as 6 text units [S2]. Every policy in the guardrail evaluates the same text and is charged for it [S2]. A 1,000-character call to a guardrail with content filters, denied topics and sensitive information filters uses one text unit from each of three separate quotas. Categories inside the content filter don't add up that way. Turning on all six content filter categories still counts as one text unit per 1,000 characters [S15].

Content filters and denied topics have separate quotas for the Classic and Standard tiers [S1, S3]. The us-east-1 defaults are [S1]:

| Policy | Text units per second | Burst | Max input size (text units) |
|---|---:|---:|---:|
| Content filters (Classic or Standard) | 200 | 1,000 | 1,000 |
| Denied topics (Classic) | 50 | 200 | 200 |
| Denied topics (Standard) | 200 | 1,000 | 1,000 |
| Sensitive information | 1,000 | 1,000 | 1,000 |
| Word filters | 500 | 1,000 | 1,000 |
| Contextual grounding | 106 | 106 | 106 |

Many other Regions start lower, at 25 text units per second for some policies [S1]. All of these quotas are adjustable in the Service Quotas console, burst and maximum input size included [S1]. Check the values for your account and Region there before you plan capacity.

The policy with the lowest quota sets your ceiling. In the table above that's denied topics on the Classic tier.

AWS doesn't document which quotas `Converse` and `InvokeModel` use when you attach a guardrail. Both evaluate your input and the model's output [S7]. We plan as if each evaluation uses the same per-policy quotas as `ApplyGuardrail`. That is our assumption, not a documented fact.

## What we measured

### Method

We ran a Python test harness against `ApplyGuardrail` and `InvokeGuardrailChecks` in one AWS test account in us-east-1, on December 29 and 30, 2026. We repeated one test in us-west-2 on December 30. Each run created its own guardrails with an explicit tier, and read the tier back with `GetGuardrail`. From the third run on, we turned off the SDK's automatic retries. Every throttle we counted from then on was one call. The raw results are listed under Sources [M1 to M10].

Our account used the us-east-1 default quotas in the table above. We checked them in Service Quotas before the runs. The documented us-west-2 defaults for denied topics (Classic) are the same: 50 text units per second, a 200-unit burst and a 200-unit maximum input size [S1].

### Results

| Test | What we sent | What happened | Source |
|---|---|---|---|
| Oversized request | 250 text units to denied topics (Classic, max 200) | `ThrottlingException`: "Input text size (250 text units) exceeds the maximum allowed (200 text units) for the denied topic policy (Classic tier)." A 150-unit call 0.2 s later passed. | [M1] |
| Small calls, sustained | 1-unit calls to denied topics (Classic) from 30 threads for 8 s | 383 calls passed before the first throttle. After that, 44.8 text units per second passed, against a quota of 50. | [M3] |
| Large calls, sustained | 100-unit calls to denied topics (Classic) from 12 threads for 10 s | 912 text units per second passed, 18 times the quota, alongside 367 throttles. | [M3] |
| Request rate | 1-unit calls to content filters from 96 threads for 8 s | Throttled at about 79 requests per second with "requests per second limit exceeded". | [M3] |
| Burst, then light traffic | 10 s of 200-unit calls to denied topics (Classic), then 1-unit calls at 5 per second | 14,000 text units accepted in 10 s, 28 times the quota. Light traffic was then throttled more and more, 100% from 130 s to 290 s after the burst. The last throttle came at 386 s. | [M4] |
| Burst, then silence | The same burst, then no traffic for 288 s, then 1-unit calls at 5 per second for 5 minutes | 1,494 of 1,500 calls passed. All 6 throttles came in the first 40 s. | [M5] |
| Same burst, us-west-2 | 10 s of 200-unit calls to denied topics (Classic), then 1-unit calls at 5 per second | 12,800 text units accepted in 10 s, 25.6 times the quota. Light traffic was 100% throttled from 50 s to 250 s, under 10% from 270 s. The last throttle came at 298 s. | [M8] |
| Same on content filters | 10 s of 1,000-unit calls to content filters (Classic), then 1-unit calls at 20 per second | 18,000 text units accepted, 9 times the quota. Light traffic was 100% throttled from 40 s to 70 s and clean from 90 s. | [M6] |
| Paced, denied topics | 200-unit calls through `TextUnitPacer` at 40 text units per second for 5 minutes, with 1-unit calls at 5 per second, then the 1-unit calls alone for 2 minutes | 60 of 60 paced calls and 2,100 of 2,100 small calls passed. 12,000 text units accepted with no throttles. | [M9] |
| Paced over the quota, denied topics | 200-unit calls through `TextUnitPacer` at 60 text units per second for 5 minutes, with 1-unit calls at 5 per second, then the 1-unit calls alone for 5 minutes | 64 of 90 paced calls passed. With the small calls, 13,806 text units were accepted during the load, 46.0 per second. 499 of 3,000 small calls were throttled. The last throttle came 21 s after the load ended. | [M10] |
| Paced, content filters | 1,000-unit calls through `TextUnitPacer` at 166 text units per second for 3 minutes, with 1-unit calls at 20 per second, then the 1-unit calls alone for 2 minutes | 30 of 30 paced calls and 6,000 of 6,000 small calls passed. 30,000 text units accepted with no throttles. | [M9] |

### What the results show

Small calls were held to the documented rate [M3]. Short bursts of large calls were not held when they arrived [M3, M4, M6, M8]. The results fit a model in which the account accepts them far above the quota and charges for them afterwards.

The block that followed matched a simple debt model. Take the text units accepted in the burst. Subtract the allowance: burst plus one second of the sustained rate, plus the sustained rate for the length of the burst. Divide the rest by the sustained rate. For the denied topic burst that gives (14,000 − 250 − 500) / 50 = 265 seconds [M4]. For the content filter burst it gives (18,000 − 1,200 − 2,000) / 200 = 74 seconds [M6]. For the us-west-2 burst it gives (12,800 − 250 − 500) / 50 = 241 seconds [M8]. The burst-plus-one-second allowance also fits the small-call test: 383 calls passed before the first throttle at 2.73 seconds, against 250 + 2.73 × 50 = 386.5 predicted [M3].

Every block ended a little after the prediction. The denied topic block ended at about 290 to 310 seconds, 25 to 45 seconds late [M4]. In us-west-2 it eased at about 260 to 270 seconds, 19 to 29 seconds late [M8]. The content filter block ended at 80 to 90 seconds, 6 to 16 seconds late [M6]. In a us-east-1 repeat of the first burst, we sent nothing for 288 seconds, 15 seconds past that run's prediction. Afterwards 1,494 of 1,500 calls passed [M5]. The extra time fits a delay of under a minute in how usage is counted. It also fits charging each throttled 1-unit call. Our tests can't tell these apart.

Throttled large calls were not charged at full size. When we paced 200-unit calls at 120% of the quota, 130% with the small calls, the account throttled 26 of 90 of them and held accepted traffic to 46.0 text units per second, 92% of the quota. If the throttled calls had counted at full size, throttling would have continued for about 85 seconds after the load ended. It stopped after 21 seconds [M10].

In our tests, the long blocks came from short bursts. A burst was accepted far above the quota and paid for later. In our one sustained-overload test, the account throttled as the load arrived and recovered 21 seconds after it stopped [M10].

Each throttle message named the limit it hit. Text-unit throttles read "Too many requests sent to ApplyGuardrail: On-demand ApplyGuardrail denied topic policy (Classic tier) text units per second limit exceeded." Request-rate throttles read "Too many requests sent to ApplyGuardrail: On-demand ApplyGuardrail requests per second limit exceeded." [M3, M6]

### Limits of these measurements

- One AWS test account, Classic tier, two policy types, two days. Most tests ran in us-east-1. Only the denied topic burst was repeated in us-west-2.
- AWS doesn't publish how Guardrails enforces burst. We don't know whether enforcement is the same in other accounts, Regions and tiers, or whether it will change.
- Each burst and the calls after it used the same guardrail. We didn't test whether a block reaches other guardrails in the same account.
- We didn't measure `Converse` or `InvokeModel` under load.
- We couldn't separate a delay in usage counting from charges for throttled small calls.
- We ran one sustained-overload test, on denied topics only.
- We tested pacing from one client process, at 90% and 93.3% of the quota, for 3 to 5 minutes. We didn't test several gateway instances sharing one quota.

## Techniques

### 1. Read the throttle message before you retry

`ApplyGuardrail` returns `ThrottlingException` for three different problems, and the message tells them apart [M1, M3]:

| Message contains | Meaning | What to do |
|---|---|---|
| "Input text size ... exceeds the maximum allowed" | The request is larger than a policy's maximum input size | Split it. Retrying the same request can't succeed. |
| "text units per second limit exceeded" | A policy's text-unit quota is used up | Back off for seconds to minutes. Slow down large inputs. |
| "requests per second limit exceeded" | The request rate is over quota | Back off briefly. Batch more blocks per call. |

The SDK's standard retry mode treats `ThrottlingException` as retryable [S9]. In our first runs, the SDK retried oversized requests that could never pass. Our code saw one `ThrottlingException` for each of two oversized requests. CloudWatch `InvocationThrottles` counted 3 for each, one per attempt the SDK made [M7]. `classify_throttle()` in [`text_unit_pacer.py`](text_unit_pacer.py) sorts a message into one of the three cases.

### 2. Back off, and don't retry straight away

At the height of a text-unit block, almost nothing on that policy passed [M4, M6, M8]. Retries sent in that time fail and add load [S8].

Use capped exponential backoff with jitter, and limit how many times you retry [S8]. In boto3, set the limit with `total_max_attempts` in the client's `Config`. The default is 3 attempts in total, including the first call [S9]. For an oversized request, set no retries at all and split the input instead. When text-unit throttles start, slow down the large inputs first. Put large documents in a queue and drain it through the pacer below. In our paced tests, small calls kept passing while the large ones ran [M9].

### 3. Pace text units on the client

In the debt model that fits our results, debt builds only when you send text faster than the policy's sustained rate, beyond the burst allowance. A client-side pacer keeps you under that rate. In our tests, 14,000 text units of 200-unit calls accepted in 10 seconds blocked denied topics for about 5 minutes [M4]. 12,000 text units of the same calls paced over 5 minutes, at 90% of the quota with small calls included, caused no throttles [M9]. On content filters, 30,000 text units paced over 3 minutes at 93.3% of the quota caused none either [M9]. Paced at 120% of the quota, 26 of 90 large calls were throttled [M10]. Set the rate under the quota.

[`text_unit_pacer.py`](text_unit_pacer.py) holds one token bucket per policy. Before each call, `acquire()` waits until every policy in your guardrail has enough text units.

```python
from text_unit_pacer import TextUnitPacer, text_units_for

# Rates a little under the us-east-1 defaults for denied topics (Classic) and content filters.
pacer = TextUnitPacer({"topic": 45, "content": 180})

def apply_paced(client, blocks, guardrail_id, version):
    pacer.acquire(text_units_for(blocks), policies=("topic", "content"))
    return client.apply_guardrail(
        guardrailIdentifier=guardrail_id, guardrailVersion=version,
        source="INPUT", content=[{"text": {"text": b}} for b in blocks],
    )
```

Set each rate a little under the quota for that policy in your account and Region. The pacer only sees its own process. If several gateway instances share one account and Region, give each instance its share of the quota, or keep the bucket in a shared store.

`text_units_for()` estimates the units a call will use. For one block, it rounds the character count up to the next 1,000 [S2]. In December, a single block of exactly 1,000,000 characters used 1,000 text units [M1]. For several blocks, it uses the total characters divided by 1,000, rounded down, plus one. That rule comes from our August 2026 run, where 30 blocks sent as three calls of exactly 10,000 characters used 33 text units, one more per call than rounding up gives [M0]. We haven't found it documented. It never estimates fewer units than rounding up.

### 4. Batch content blocks

`ApplyGuardrail` accepts a list of content blocks in one request [S10]. If you chunk a long document anyway, send all the chunks in one call. That lowers your request rate.

Take a 10,000-character document split into ten 1,000-character chunks. Sent one at a time, that's ten calls. At 500 documents per second, that's 5,000 requests per second. Sent as one batch, the same traffic needs 500.

```python
def apply_guardrail_batched(client, text, guardrail_id, guardrail_version="DRAFT",
                            chunk_chars=1000):
    chunks = [text[i:i + chunk_chars] for i in range(0, len(text), chunk_chars)]
    content_blocks = [{"text": {"text": chunk}} for chunk in chunks]

    return client.apply_guardrail(
        guardrailIdentifier=guardrail_id,
        guardrailVersion=guardrail_version,
        source="INPUT",
        content=content_blocks,
    )
```

Know what comes back. In our August run, a batched call returned one top-level action and one assessment for the whole call. A prompt injection inside a batch of two blocks came back as `PROMPT_ATTACK` `BLOCKED` [M0]. The response didn't say which block caused it. If your application needs to know, check the blocks from a flagged call again in smaller calls.

Batching barely changes text units. You send the same characters. In our August run, five 1,500-character blocks used 10 text units as five calls and 8 as one call [M0]. Batching does little for a text-unit throttle.

Keep each call at or under the smallest maximum input size among your policies. For denied topics on the Classic tier in us-east-1, that's 200 text units [S1]. Larger calls are rejected [M1]. Check a batch with `text_units_for()` before you send it.

Cutting text every 1,000 characters can split a phrase across two blocks. We haven't tested whether Guardrails detects a banned term or a prompt injection split across two blocks. For untrusted input, use overlapping chunks or split on sentence or paragraph boundaries.

### 5. Cache repeated content

If your requests carry a system prompt and RAG context, much of their text repeats. The system prompt is the same on every call. RAG passages come from a knowledge base, and popular passages come back on many requests. If you cache guardrail results for the repeated parts, you evaluate them once. That lowers both requests and text units.

Say each request carries a 2,000-character system prompt, 3,000 characters of RAG context and a 500-character user message. That's 5,500 characters in three blocks: 6 text units by the multi-block rule above, or 3,000 text units per second at 500 requests per second. If the system prompt and RAG context come from the cache, 500 characters go to the API. That's 1 text unit instead of 6, and about 9% of the original characters. That figure is arithmetic for this example. Your savings depend on your hit rate.

The cache key combines a hash of the content with the guardrail version. When you change the guardrail, results from the old version stop matching. Each content type gets its own time to live. The sample code uses 24 hours for system prompts and one hour for RAG context. User input is never cached. It's different every time, and it's the content you trust least.

```python
def apply_with_cache(client, text, content_type, guardrail_id, version, cache):
    def _call():
        return client.apply_guardrail(
            guardrailIdentifier=guardrail_id, guardrailVersion=version,
            source="INPUT", content=[{"text": {"text": text}}],
        )

    if content_type == "user_input":
        return _call()

    cached = cache.get(text, version)
    if cached is not None:
        return cached

    result = _call()
    ttl = SYSTEM_PROMPT_TTL if content_type == "system_prompt" else RAG_CONTEXT_TTL
    cache.put(text, version, result, ttl)
    return result
```

`GuardrailCache` in [`guardrail_optimizer.py`](guardrail_optimizer.py) keeps entries in process memory. If your gateway runs on several instances, use a shared store such as Amazon ElastiCache.

### 6. Apply guardrails selectively

Some of the content in a request came from you. Your team wrote the system prompt, and your own services produced the tool output. Evaluating that text on every request spends quota on content you already trust.

Evaluate user input, and any model output shown to users, every time. Evaluate the system prompt once at deploy time and cache the result. Skip output from trusted internal tools. Send RAG context only when it isn't in the cache.

```python
def apply_selective(client, request, guardrail_id, version, cache=None):
    blocks = [{"text": {"text": request["user_input"]}}]
    for ctx in request.get("rag_contexts", []):
        if cache is None or cache.get(ctx, version) is None:
            blocks.append({"text": {"text": ctx}})

    return client.apply_guardrail(
        guardrailIdentifier=guardrail_id, guardrailVersion=version,
        source="INPUT", content=blocks,
    )
```

This function doesn't write RAG passages back to the cache. The batched response doesn't say which passage caused an intervention. Fill the cache for RAG passages when you add them to your knowledge base.

If you call models through `InvokeModel` or `Converse` with a guardrail attached, you can tag the parts of the prompt the guardrail should evaluate, and it skips the rest [S11].

Skip content only if users can't reach it. A tool that echoes user text, or a document a user can upload to your knowledge base, turns trusted content into user content. Review what you skip each time you add a tool or a data source.

### 7. Pick the tier on purpose

In us-east-1, denied topics on the Standard tier get 200 text units per second, a 1,000-unit burst and a 1,000-unit maximum input size. On Classic they get 50, 200 and 200 [S1]. If denied topics are what throttles you, moving that policy to Standard raises its sustained rate four times.

Standard tier requires cross-Region inference. Evaluations can run in other Regions in the same geography [S3]. Check that this fits your data residency rules. The tiers have separate quotas [S1]. Check the Standard values in Service Quotas before you switch.

### 8. Use InvokeGuardrailChecks for detect-only checks

`InvokeGuardrailChecks` runs content filters, prompt attack detection and sensitive information checks without a guardrail resource [S6]. Its quota is 1,500 requests per minute per account and Region, with a burst of 1,500 requests. Both are adjustable [S1, S6]. No text-units-per-second quota is listed for it [S1, S6].

Know four things before you move traffic to it:

1. **It only detects.** It returns a score from 0 to 1 for each check and blocks nothing. Your code decides whether to block, redact or log [S6].
2. **It covers three checks.** Denied topics, word filters and contextual grounding stay on `ApplyGuardrail` [S6]. It's available in seven Regions: US East (N. Virginia), US East (Ohio), US West (Oregon), Europe (London), Europe (Stockholm), Asia Pacific (Tokyo) and Asia Pacific (Sydney) [S6].
3. **It caps request size.** In our tests, a request with 100,000 characters passed. One with 100,001 failed with `ValidationException`: "Total text content size (100001 characters) exceeds the maximum allowed (100000)." A single text block of 1,500,000 characters failed against a 1,000,000-character maximum [M1, M2]. We didn't find either limit documented. A 1,000,000-character document needs at least 10 calls.
4. **Its quota is shared.** AWS WAF AI Security calls `InvokeGuardrailChecks` with a role in your account [S12]. Amazon Bedrock AgentCore policy guardrails call it as well [S13]. They draw on the same 1,500 requests per minute as your own calls. When WAF's calls fail, WAF lets the message through without a check by default, and it pauses calls for up to a minute after repeated failures [S14]. AgentCore denies the request [S13].

The quotas page also says a burst can be throttled even when traffic averages under the per-minute limit, and recommends exponential backoff with jitter [S6]. 1,500 requests per minute averages 25 per second.

### 9. Count enforced guardrails

An organization or account can enforce guardrails on model calls. Each enforced guardrail is counted against the account making the call, per safeguard, on top of the guardrail in the request [S4]. One call can use two or three times the text units you planned for. Check for enforced guardrails before you size quotas.

### 10. Spread load across Regions or accounts

Guardrails quotas are per account and per Region [S1]. Each Region or account you add brings its own quotas. Check your data residency rules before you route traffic to another Region, and check where Bedrock is available on the [endpoints page](https://docs.aws.amazon.com/general/latest/gr/bedrock.html) [S1].

## Putting them together

The techniques split into two groups. Selective application, caching and batching lower how much quota each request needs. Pacing, backoff and tier choice keep you from going over what's left.

```
User request → AI gateway → [cache check] → [selective filter] → [batch] → [pacer] → ApplyGuardrail → response
                                                                              ↑
                                                         [classify throttle, back off, split oversized]
```

Run the cache check first. It makes no API call.

## Monitoring

Guardrails metrics are in the `AWS/Bedrock/Guardrails` CloudWatch namespace [S5].

- `InvocationThrottles` counts throttled calls [S5]. In our tests it also counted SDK retries of oversized requests [M7].
- `TextUnitCount` counts text units used. Break it down by the `GuardrailPolicyType` dimension to see which policy uses the most [S5].
- `Invocations` counts calls. Throttled calls aren't counted in it [S5]. Read it with `InvocationThrottles`.

The metrics reference lists these metrics for the `ApplyGuardrail` operation only [S5]. If you call `InvokeGuardrailChecks`, count its throttles in your own code.

Log the message type from `classify_throttle()` in your gateway. Also log the cache hit rate, the blocks skipped by selective application, the average blocks per batched call and the time your pacer spends waiting.

## Best practices

- Read the throttle message before you retry. Never retry an oversized request.
- Limit retries, and back off with jitter.
- Pace text units per policy, under the quota for your account and Region.
- Cache system prompts and RAG context. Put the guardrail version in the cache key. Never cache user input.
- Review your selective filters each time you add a tool or a data source.
- Test with real traffic in [detect mode](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-harmful-content-handling-options.html) before you block users.
- Request a quota increase for the policy and tier the throttle message names. Requests per second and each policy's text units per second, burst and maximum input size are adjustable [S1].

## Clean up

If you created the test guardrail, delete it:

```bash
python3 delete_guardrail.py --guardrail-id <id>
```

Or delete it in the [Amazon Bedrock Guardrails console](https://console.aws.amazon.com/bedrock/home#/guardrails): select the guardrail, choose **Delete** and confirm.

## Conclusion

In our tests, a Guardrails quota let a burst of large calls through and then throttled later calls on that policy until the excess was paid back. A 10-second burst blocked light traffic for about 5 minutes [M4]. Pacing a similar volume under the quota caused no throttles [M9]. Pace large inputs per policy, read the throttle message, and back off instead of retrying at once. Then lower the load with caching, batching and selective application.

To try it, follow the quick start in the [companion repository](https://github.com/aws-samples/sample-bedrock-guardrails-throughput-optimization), then:

1. Classify throttle messages and turn off retries for oversized requests.
2. Add the pacer with rates under your quotas.
3. Cache system prompts and RAG context.
4. Batch the chunks of large inputs.
5. Skip trusted content.
6. Watch the CloudWatch metrics above as you roll out each step.

## Sources

AWS documentation, read December 29 and 30, 2026. S1 was re-read on December 30 and matched the table above.

- [S1] Amazon Bedrock endpoints and quotas: https://docs.aws.amazon.com/general/latest/gr/bedrock.html
- [S2] Amazon Bedrock pricing: https://aws.amazon.com/bedrock/pricing/
- [S3] Safeguard tiers for guardrails policies: https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-tiers.html
- [S4] Guardrails enforcements: https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-enforcements.html
- [S5] Monitor Guardrails with CloudWatch metrics: https://docs.aws.amazon.com/bedrock/latest/userguide/monitoring-guardrails-cw-metrics.html
- [S6] Use the InvokeGuardrailChecks API, and its Quotas page: https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-use-invoke-guardrail-checks.html and https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-use-invoke-guardrail-checks-quotas.html
- [S7] How Amazon Bedrock Guardrails works: https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-how.html
- [S8] Timeouts, retries, and backoff with jitter (Amazon Builders' Library): https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter
- [S9] Boto3 retries: https://docs.aws.amazon.com/boto3/latest/guide/retries.html
- [S10] ApplyGuardrail API reference: https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ApplyGuardrail.html
- [S11] Apply tags to user input to filter content: https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-tagging.html
- [S12] AWS WAF AI Security role: https://docs.aws.amazon.com/waf/latest/developerguide/waf-ai-security-role.html
- [S13] AgentCore guardrails in policies: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-guardrails-in-policies.html
- [S14] AWS WAF AI Security components: https://docs.aws.amazon.com/waf/latest/developerguide/waf-ai-security-components.html
- [S15] Best practices for applying Amazon Bedrock Guardrails to code generation workflows: https://aws.amazon.com/blogs/machine-learning/best-practices-for-applying-amazon-bedrock-guardrails-to-code-generation-workflows/

Our measurements:

- [M0] [`batch-test-results-20260812-182047.json`](batch-test-results-20260812-182047.json), us-east-1, August 12, 2026
- [M1] [`results-20261229-213927.json`](results/results-20261229-213927.json), us-east-1, December 29, 2026
- [M2] [`results-20261229-214427.json`](results/results-20261229-214427.json), December 29, 2026
- [M3] [`results-20261229-220050.json`](results/results-20261229-220050.json), December 29, 2026
- [M4] [`results-20261229-223104.json`](results/results-20261229-223104.json), December 29, 2026
- [M5] [`results-20261229-233105.json`](results/results-20261229-233105.json), December 29, 2026
- [M6] [`results-20261230-151734.json`](results/results-20261230-151734.json), December 30, 2026
- [M7] [`cw-20261229-2100-2145.json`](results/cw-20261229-2100-2145.json), CloudWatch `AWS/Bedrock/Guardrails` metrics for the test account, us-east-1, 21:00 to 21:45 UTC on December 29, 2026, read with [`cw_metrics.py`](analysis/cw_metrics.py) on December 30
- [M8] [`results-20261230-153712.json`](results/results-20261230-153712.json), us-west-2, December 30, 2026
- [M9] [`results-20261230-161358.json`](results/results-20261230-161358.json), us-east-1, December 30, 2026
- [M10] [`results-20261230-163312.json`](results/results-20261230-163312.json), us-east-1, December 30, 2026

## About the author

**Guruprasad Seeryada** is a Senior Technical Account Manager at AWS Enterprise Support based in Atlanta, GA. He works with enterprise customers in the financial services industry to optimize their AWS architectures for resilience, security, and performance.
