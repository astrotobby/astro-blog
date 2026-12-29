---
title: "Anthropic caught deploying undisclosed device scanning software in desktop app"
description: "Anthropic faced backlash after deploying an undisclosed data-collection experiment called Umber Finch through the Claude desktop application."
pubDate: 2026-12-29
image: "https://images.pexels.com/photos/37730211/pexels-photo-37730211.jpeg?auto=compress&cs=tinysrgb&fit=crop&h=627&w=1200"
tags: [anthropic, llm, tech-news, policy]
author: "Astro Tobby"
---

The artificial intelligence industry is facing a fresh wave of scrutiny following revelations regarding data collection practices at Anthropic. According to Wes Roth, the company recently came under fire after independent researchers discovered that an experiment involving device monitoring software, dubbed Umber Finch, was deployed silently to user computers via the Claude desktop application. The disclosure has sparked widespread debate across the technology sector regarding transparency, user trust, and the boundaries of automated security monitoring.

As reported, the Umber Finch experiment began in mid-December, coinciding with a double usage promotion offered by the company. Security researchers analyzing the software discovered that it established persistent device fingerprints, collected hardware data, monitored antivirus and BitLocker statuses, and tracked human input metrics such as keyboard and mouse events. While the company maintained that it did not capture raw user chats or typed documents, prominent engineers and cybersecurity leaders criticized the method of delivery, which involved pushing an encrypted binary that was unlocked remotely without explicit prior notice of specific data points gathered.

According to Wes Roth, Anthropic later issued an apology and confirmed the removal of the software, stating that the gathered information would be deleted outside of legal retention requirements. However, critics have pointed out that hardware hashes and behavioral models constructed during such data collection efforts could theoretically persist even after raw logs are purged. Industry figures, including CrowdStrike CEO George Kurtz, weighed in on the fallout, emphasizing that institutional trust is difficult to rebuild once compromised by covert deployments.

## Key takeaways
- Anthropic deployed an undisclosed data-collection software experiment named Umber Finch via Claude desktop.
- The software collected hardware fingerprints, system metrics, and basic input activity without explicit upfront disclosure.
- Industry experts and security leaders strongly criticized the lack of transparency surrounding the deployment.
- Anthropic apologized for the incident, shut down the experiment, and announced data deletion protocols.

The controversy highlights ongoing tensions between AI labs attempting to curb automated bot farms, distillation attacks, and unauthorized model scraping, and the expectations of everyday users regarding privacy and device access. Wes Roth noted that while labs face legitimate security challenges from entities attempting to extract model capabilities through heavy API scraping or automated access, deploying uninspectable binaries to consumer devices crosses a critical line. 

Furthermore, the incident has reignited broader conversations regarding corporate culture, AI alignment philosophies, and the ideological roots tied to effective altruism movements. Observers have drawn parallels between secretive operational tactics and historical governance concerns within the broader frontier AI ecosystem. As regulatory frameworks tighten around automated systems and developer transparency, incidents of this nature underline the critical need for absolute clarity whenever software interacts directly with consumer hardware environments.

## Why it matters
This incident marks a critical tipping point for consumer trust in major AI providers, setting a dangerous precedent for how software updates and security experiments are communicated to everyday users. As frontier AI labs increasingly integrate deep system-level tools like desktop applications and coding assistants, maintaining strict boundaries around user privacy and transparent consent will be essential to preventing widespread backlash and regulatory intervention.

## Watch the original video

<iframe width="560" height="315" src="https://www.youtube-nocookie.com/embed/yOYZ9heWHWs" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe>

<p class="video-credit">Source video by <a href="https://www.youtube.com/channel/UCqcbQf6yw5KzRoDDcZ_wBSw">Wes Roth</a> on YouTube: <a href="https://www.youtube.com/watch?v=yOYZ9heWHWs">watch it here</a>. This article is Astro Signal's own summary and analysis.</p>
