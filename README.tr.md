<!-- mcp-name: io.github.ffroliva/gflow-cli -->

<p align="center">
  <a href="https://ffroliva.github.io/gflow-cli/"><img src="https://raw.githubusercontent.com/ffroliva/gflow-cli/develop/docs/assets/social/logo.png" alt="gflow" width="260"></a>
</p>

# gflow (gflow-cli): Google Flow (Veo 3.1, Omni, Nano Banana) için MCP sunucusu ve CLI

[English](README.md) | [简体中文](README.zh-CN.md) | **Türkçe** | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md)

> **gflow (`gflow-cli`), [Google Flow](https://labs.google/fx/tools/flow) platformunu otomatikleştiren açık kaynaklı bir MCP sunucusu ve komut satırı aracıdır.** Claude Code, Claude Desktop, Cursor, Codex, VS Code veya terminalinizden kendi Google hesabınızın Flow kredilerini kullanarak Veo 3.1 ve Omni videoları ile Nano Banana görselleri üretir. `gflow`'u Google Flow CLI veya Veo MCP sunucusu olarak kullanabilirsiniz. PyPI üzerinden `uv tool install gflow-cli` ile kurun (MIT, macOS, Windows ve Linux).

> Bu, [README.md](README.md) belgesinin Türkçe çevirisidir. Farklılık olması durumunda İngilizce sürüm geçerlidir. Komutlar, bayraklar, ortam değişkenleri ve program çıktıları İngilizce bırakılmıştır. Bir çeviri hatası mı buldunuz? Bir [issue](https://github.com/ffroliva/gflow-cli/issues) veya pull request açın.

## Kurulum betiğini çalıştırma

Sihirbazı şimdi başlatmak için [develop dalında](https://github.com/ffroliva/gflow-cli/tree/develop) depo kök dizininden [uv](https://docs.astral.sh/uv/getting-started/installation/) ile şu komutu çalıştırın.

```bash
uv run --frozen gflow setup
```

Bir MCP istemcisini bu şekilde bağlarsanız depoyu ve `.venv` dizinini aynı konumda tutun. Depoyu taşırsanız ortamı `uv sync` ile yeniden oluşturun. İstemcideki `gflow` sunucu komutunu `.venv/bin/gflow` dosyasının (Windows’ta `.venv\Scripts\gflow.exe`) yeni mutlak yoluyla değiştirip istemciyi yeniden başlatın. Sihirbaz mevcut kayıtları korur.

> **PyPI’daki 0.124.0 sürümünde** `gflow setup` yoktur. Aşağıdaki betikler bu sürümü ilk kez kurarken CLI’ı yükler ve ardından 11 çıkış koduyla durur. Sihirbazı kullanmak için yukarıdaki komutu çalıştırın.

Depo kök dizininde işletim sisteminize uygun komutu çalıştırın.

**Windows · PowerShell** · [install.ps1](https://github.com/ffroliva/gflow-cli/blob/develop/install.ps1)

```powershell
.\install.ps1
```

**macOS / Linux · Bash** · [install.sh](https://github.com/ffroliva/gflow-cli/blob/develop/install.sh)

```bash
bash ./install.sh
```

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-ffroliva-gflow-cli-9b16404d/badge.svg)](https://www.tensorblock.co/mcp/servers/github-ffroliva-gflow-cli-9b16404d)

[![PyPI version](https://img.shields.io/pypi/v/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![CI](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/pypi/pyversions/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-beta-blue.svg)](docs/PROJECT_STATUS.md)
[![Coverage](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=coverage)](https://sonarcloud.io/component_measures?id=ffroliva_gflow-cli&metric=coverage)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ffroliva/gflow-cli/badge)](https://scorecard.dev/viewer/?uri=github.com/ffroliva/gflow-cli)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/ffroliva/gflow-cli)

<p align="center">
  <a href="https://trendshift.io/repositories/51593?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/repositories/51593" alt="ffroliva/gflow-cli on Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/51593?utm_source=trendshift-badge&amp;utm_medium=badge&amp;utm_campaign=badge-trendshift-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/51593/daily?language=Python" alt="ffroliva/gflow-cli daily Trendshift rank, Python" width="250" height="55"/></a>
</p>

**Neden var: otomasyon.** gflow-cli; ajanların, harness'lerin ve betiklerin kullanıcının kendi Google Flow hesabında görsel ve videoları öngörülebilir biçimde üretmesini ve kullanıcının parasını ödediği kredileri doğru, hesabı sorulabilir bir yoldan harcamasını sağlar. Bu kullanıcılar için Flow'un web arayüzü gürültüden ibarettir. Tarayıcı yalnızca kesinlikle gerekli olduğu yerde, her isteğin taşıdığı reCAPTCHA belirtecini üretmek için kullanılır ve varsayılan olarak başsız (headless) çalışır; ölçülmüş istek biçimleri ardından Flow'a doğrudan HTTP üzerinden gider. Hangi komutların tarayıcıyı nasıl kullandığı, komut komut [BROWSER_MODES](docs/BROWSER_MODES.md) belgesinde listelenir. Kalan sınırlamalar [Mimari ve mevcut sınırlamalar](#mimari-ve-mevcut-sınırlamalar) bölümünde belirtilmiştir.

<!-- browser-modes-table -->

Varsayılan `GFLOW_CLI_BROWSER_VISIBILITY=auto` ile hangi komutların tarayıcı açtığı (tek kaynak olan [BROWSER_MODES](docs/BROWSER_MODES.md) belgesinden kopyalanmıştır):

**Başsız (headless)** (doğrudan HTTP; tarayıcı yalnızca reCAPTCHA belirtecini üretir)

| Komut | v0.124.0'daki tarayıcı kipi | Neden |
|---|---|---|
| `image t2i` | headless | `nano2` ile beş klasik ölçülmüş en-boy oranından birinde (adet 1-4) veya `nano2-lite` / `nano3` ile 9:16, adet 1, referanssız metinden görsele; `--thinking-level` olmadan: ölçülmüş görsel biçimleri (dokuz açılır menü oranı Flow'un pencereli arayüzünü kullanır) |
| `image generate` | headless | `t2i` veya `i2i` olarak çözümlenir; çözümlenen komuta aynı kurallar uygulanır |
| `image i2i` | headless | Ölçülmüş referans biçimleri ([DIRECT_TRANSPORT](docs/DIRECT_TRANSPORT.md)): `nano2` ile tek görsel referansı (projede, açıklamalı olsun olmasın, veya başka bir projeden; adet 1-4) ya da 2 ila 4 farklı açıklamalı referans (9:16, adet 1; proje içindeki için yerel dosya tutulmamış olmalı); `nano2-lite` / `nano3` ile başka bir projeden tek görsel (9:16, adet 1); veya `--reference-entity` ile `--reference-entity-name` birlikte verilen tek bir kayıtlı karakter (adet 1-4); hiçbiri `--thinking-level` ile değil ve yalnızca ölçülmüş beş en-boy oranında |
| `run` | satır başına | Her görsel satırı kendi biçimine göre yönlendirilir; `"ref"` veya karakter içeren bir satır arayüz yolunu izler ve herhangi bir arayüz satırı olan çalıştırma, tüm çalıştırma boyunca pencereli başlar |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`, 9:16 veya 16:9, adet 1: ölçülmüş metinden videoya anahtarı. `--model` verilmezse anahtar, hesabın Flow ayarlarında seçili modelden kurulur ve bu seçim ölçülmüş bir anahtar oluşturuyorsa komut doğrudan gider |
| `video i2v` | headless | **Yerel** bir başlangıç karesi, 9:16, varsayılan model (Veo 3.1 Lite) veya `--model veo-lite`, `--duration` / `--resolution` olmadan: ölçülmüş görselden videoya anahtarı. EXIF yönü çeyrek dönüş olan bir JPEG (dik çekilmiş telefon fotoğrafı) arayüz yolunu izler |
| `video generate` | headless | `t2v` / `i2v` / `r2v` olarak çözümlenir; çözümlenen komutun kuralları geçerlidir |
| `video upscale` | headless | Workflow kimliği ve 16:9 veya 9:16 en-boy oranı olan kataloglanmış bir klip, herhangi bir model: 1080p ve 720p Flow'un dışa aktarma isteği üzerinden (belirteç tarayıcıda üretilir), 720p orijinal ve 270p GIF belirteçsiz okunur. 4K, ölçülmeden, karar gereği aynı yoldan gider (Ultra hesabı yok; kredi harcar); `GFLOW_CLI_MAX_CREDITS` ayarlıysa menüde kalır ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `image upscale` | headless | Tarayıcıda üretilen belirteçle Flow'un yükseltme isteği üzerinden 2K, iki hesapta ölçüldü, 0 kredi ([#1592](https://github.com/ffroliva/gflow-cli/issues/1592)). Başsız belirteci reddeden hesap bir kez pencereli olarak yeniden denenir. 4K karar gereği aynı yoldan gider (ölçülmedi) |
| `image layers` | headless | `flow.google.com` üzerinde başsız belirteç üretimiyle doğrudan HTTP üzerinden tek istekte çok katmanlı ayırma (`b7qELb`), 0 Veo kredisi (vekil sunucu altında sayfa içi başsız yedek; projeyi otomatik oluşturma pencereli kalır) |
| `image svg` | headless | `flow.google.com` üzerinde başsız belirteç üretimiyle doğrudan HTTP üzerinden tek istekte katmanlı SVG (`NY6MHc`), 0 Veo kredisi (vekil sunucu altında sayfa içi başsız yedek; projeyi otomatik oluşturma pencereli kalır) |
| `video chain` | klip başına | Her klip ölçülmüş bir biçimdeyse doğrudan; herhangi bir arayüz klibi olan zincir, tüm zincir boyunca pencereli başlar |
| `serve` | aynı kurallar | MCP araçları ve HTTP uç noktası her isteği CLI ile tamamen aynı şekilde yönlendirir; `browser_visibility`, `--browser-visibility` bayrağının çağrı başına karşılığıdır |
| `mcp run` | aynı kurallar | `serve` gibi |

**Başsız (headless)** (Flow'un arayüzü, başsız ölçüldü)

| Komut | Tarayıcı kipi | Neden |
|---|---|---|
| `video extend` | `flow.google.com` üzerinde headless; labs.google üzerinde headed | Flow'un Extend denetimini sürer; ücretli bir başsız uzatma ölçüldü ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `GFLOW_CLI_TRANSPORT=ui_automation` pencereli tutar |
| `media trash` | none veya headless | Doğrudan okuma kullanılabiliyorsa tarayıcısız gönderilir; aksi halde bir flow.google.com sayfasından, başsız ölçüldü ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `media restore` da öyle. `GFLOW_CLI_TRANSPORT=ui_automation` sayfa yedeğini pencereli tutar |
| `image i2i --ref` | tek yerel dosyayla headless | Mevcut bir projede tek yerel referans dosyası, dosya yüklendikten sonra doğrudan gidecek bir istekte: yeni dosya yüklenip doğrudan üretilir, projede zaten bulunan dosya Flow'un arayüzünden eklenir; ikisi de başsız tarayıcıdan ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Daha fazla dosya, başka bir referans, karakter veya ölçülmemiş model pencereli tutar |
| `image upload --project` | mevcut bir projeye headless | Yerel bir `image i2i --ref` dosyasının izlediği yüklemenin aynısı; karar gereği o satırı izler ([#1200](https://github.com/ffroliva/gflow-cli/issues/1200)). `--project` olmadan yeni proje Flow'un arayüzünde, pencereli oluşturulur |
| `video upscale --scale 720p` (menu) | `flow.google.com` üzerinde headless | Doğrudan satırın kapsamadığı klip indirme menüsünü sürer; 720p ve 270p GIF başsız ölçüldü, 0 kredi ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 4k` (menu) | `flow.google.com` üzerinde headless (ölçülmedi) | Doğrudan satırın kapsamadığı klip veya kredi sınırlı 4K. Yalnızca Ultra; tıklamada kredi harcar; karar gereği ölçülmüş menü yolunu izler ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video t2v --max-credits` | yalnızca sınır arayüz gerektirdiğinde headless | Açıkça belirtilmiş, kredi sınırlı ve ölçülmüş bir anahtar (örneğin `--model omni-1.2-flash --duration 4 --resolution 360p`) Flow'un teklifini başsız okur ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video r2v --ref` | tek yerel görselle headless | Tam olarak bir yerel görselden referanstan videoya (kayıtlı varlık, karakter veya `@` anması yok, tek çıktı) Flow'un düzenleyicisini başsız çalıştırır; pencereli kontrole karşı başsız ölçüldü ve ücretli bir başsız çalıştırma tamamlandı ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` | düz film için headless | Karakteri ve talimat kartı olmayan bir manifest her sahneyi Flow'un düzenleyicisinden başsız çalıştırır; ücretli bir başsız çalıştırma ve e2e tamamlandı ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

**Pencereli (headed)** (Flow'un arayüzü)

| Komut | v0.124.0'daki tarayıcı kipi | Neden |
|---|---|---|
| `auth login` | headed | Etkileşimli oturum açma; bir kez ekran gerekir |
| `auth accept-upload-terms` | headed | Hesap sahibi Flow'un video yükleme koşullarını profil başına bir kez, terminalden kaydeder; değerin başsız kalıcılığı ölçülmedi |
| `auth open` | headed | Mevcut bir profilde, kendiliğinden kapanmayan etkileşimli tarayıcı oturumu ([#1788](https://github.com/ffroliva/gflow-cli/issues/1788)) |
| `image batch` | headed | Sayfada kalıcı arayüz yığını düzenleyiciyi sürer; flow.google.com sunulan bir hesapta gflow bunu henüz süremez (çıkış 36, [#639](https://github.com/ffroliva/gflow-cli/issues/639)) |
| `image upscale` (menu) | headed | İndirme menüsü, kapatma anahtarı altında, vekil sunucuyla veya doğrudan istek gönderilemediğinde çalışır (labs.google bunun yerine pencereli tarayıcıdan `upsampleImage` gönderir); iki hesaptan birinde başsız reddedilirken pencereli geçti ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` (with characters or instruction cards) | headed | Karakterler ve talimat kartları Flow'un arayüzünde kurulur; bu başsız ölçülmedi |
| agent-only composer | komutun kendi başlatması (ölçülmedi) | Yalnızca sayfa yüklendikten sonra tanınır, bu yüzden komutun başlattığı tarayıcıda çalışır; mevcut hiçbir hesaba sunulmadı ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), dolayısıyla üzerinde başsız ölçülmedi |
| `video r2v` (other shapes) | headed | İki veya daha fazla referans, kayıtlı varlık, karakter veya `@` anması başsız ölçülmedi |
| `video edit` | headed | flow.google.com sunulan bir hesapta düzenleme sürücüsü, gönderim iptal edilmiş halde denetlenen `jIps6` isteğine ulaşır: medya kimliğiyle mevcut bir klip için $0 e2e'de pencereli ve $0 spike'ta başsız; yerel bir klip için yalnızca $0 e2e'de pencereli (2026-12-08, [#1605](https://github.com/ffroliva/gflow-cli/issues/1605)); ücretli bir başsız düzenleme ölçülmedi |
| `video i2v --end-frame` | headed | Ölçülmüş bir biçim değil; ücretli bir başsız çalıştırma reddedilirken pencereli tamamlandı ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 1080p` (menu) | headed | Doğrudan satırın kapsamadığı bir klibin 1080p'si indirme menüsünü sürer; başsız ölçülmedi |
| `scene create` | headed | Sahneler arayüzde kurulur; flow.google.com sunulan bir hesapta başsız da pencereli de reddedilir |
| `scene show` | headed | Sahneyi arayüzde okur; `scene create` gibi flow.google.com üzerinde reddedilir |
| `character create` | headed | Karakter oluşturma bir arayüz yüzeyidir |
| `character list` | headed | Projenin karakterlerini arayüzde okur (`character show` ve `character rm` de öyle) |
| `instructions add` | headed | Ajan kipi talimat kartları bir arayüz yüzeyidir (her `instructions` alt komutu); flow.google.com sunulan bir hesapta başsız da pencereli de reddedilir |
| `project create` | headed | Projeyi arayüzde oluşturur (`project rename` de öyle); `GFLOW_CLI_WIRE_WRITES=1` (varsayılan olarak kapalı) ile tek başına oluşturma, Flow'un oluşturma isteğini tarayıcısız gönderir ([BROWSER_MODES](docs/BROWSER_MODES.md)) |
| `doctor --composer` | headed | Bir projeyi açıp hangi düzenleyicinin işlendiğini okur, proje sayfasında hiçbir şeye tıklamaz; düz `doctor` tarayıcı açmaz |
| `video t2v --max-credits` (other shapes) | headed | Ölçülmemiş biçimdeki kredi sınırlı bir video Flow'un teklifini arayüzde okur; doğrudan videonun aktarım protokolünde teklifi yoktur |

**Tarayıcı yok**

| Komut | v0.124.0'daki tarayıcı kipi | Neden |
|---|---|---|
| `video assemble` | none | Yerel ffmpeg işlemi |
| `video seam` | none | Yerel video analizi |
| `video captions` | none | Yerel ffmpeg işlemi |
| `image pptx` | none | Yerel SVG'den PowerPoint'e dönüştürme |
| `video transcribe` | none | Yapılandırılmış döküm uç noktasını çağırır |
| `voice tts` | none | Yapılandırılmış metinden konuşmaya servisini çağırır |
| `audio narrate` (deprecated) | none | Yapılandırılmış metinden konuşmaya servisini çağırır |
| `audio generate` | none | ElevenLabs ses efekti üretimini çağırır (`ELEVENLABS_API_KEY`); Flow hesabı veya kredisi gerekmez |
| `docs` | none | Pakete dahil belgeler |
| `data list` | none | Yerel katalog (`data sync` dışındaki her `data` alt komutu) |
| `data sync` | flow.google.com üzerinde none; labs.google üzerinde headed | Proje başlıkları, ardından açıklamalar ve varlık durumu, flow.google.com üzerinde doğrudan okunur ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), [#1815](https://github.com/ffroliva/gflow-cli/issues/1815)); labs.google üzerinde her proje profilin tarayıcısında okunur |
| `telemetry status` | none | Yerel ayarlar ve haftalık tek bir yükleme (her `telemetry` alt komutu) |
| `update` | none | Kurucuyu çalıştırır |
| `models list` | none | Canlı kaldırılma tarihleri, varsayılan profil üzerinden (çerezleri) günde en fazla bir kez okunur; yedek statik tablodur; `--refresh` okumayı zorlar (`models show` da öyle) |
| `capabilities` | none | Statik yetenek raporu |
| `request-key` | none | Bir komut satırını ve adını verdiği yerel dosyaları okur |
| `cancel` | none | Yerel iş kuyruğu |
| `reconcile` | none | Sonucu bilinmeyen bir kuyruk işini kesinleştirmek için işin Flow projesini doğrudan okur ([#1199](https://github.com/ffroliva/gflow-cli/issues/1199)) |
| `auth renew` | none veya headless | Kayıtlı oturumları oturum açmadan, başsız yeniler |
| `credits user` | none veya headless | Kayıtlı oturum kabul edildiğinde doğrudan okunur; aksi halde profilin tarayıcısında (`credits list` de öyle) |
| `collection list` | none veya headless | Doğrudan okuma kullanılabiliyorsa tarayıcı açmaz; aksi halde başsız bir flow.google.com sayfası kullanır. `create`, `move`, `rename` ve `delete` de öyle; yeni klasör oluşturma (`create`, `move --create-if-missing`), `GFLOW_CLI_WIRE_WRITES=1` ayarlı ve doğrudan yazma kullanılabilir olmadıkça başsız sayfayı kullanır |
| `setup` | none; oturum açarken headed | Tanılama pencere açmaz; Chrome ile oturum açma seçilirse pencere açılır |
| `video upscale` | none, aksi halde yukarıdaki gibi | 270p GIF, 720p orijinal ve Flow'un zaten tuttuğu bir dışa aktarma kayıtlı oturumla doğrudan okunur; belirteç gerektiren her şey başsız çalışır, başarısız her okuma da öyle ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

Flow'un olağandışı etkinlik diyerek reddettiği bir doğrudan gönderim, yeni bir başsız tarayıcıdan **bir kez** yeniden denenir; ikinci ret kesindir ve pencereli tarayıcı yalnızca `--browser-visibility headed` (veya `GFLOW_CLI_BROWSER_VISIBILITY=headed`) ayarlandığında açılır. Windows'ta ölçülmüştür; macOS ve Linux ölçülmemiştir. Yönlendirme kuralı ve arayüz yolunu zorunlu kılan koşullar: [BROWSER_MODES](docs/BROWSER_MODES.md).

<!-- /browser-modes-table -->

Bağımsız bir projedir, Google ile bağlantılı değildir. Kendi oturum açmış Flow oturumunuz üzerinde çalışır; bu nedenle hesabınız için Google'ın koşulları geçerlidir: [DISCLAIMER](DISCLAIMER.md) ve [ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md) belgelerini okuyun.

## Bir bakışta gflow-cli

| | |
|---|---|
| **Nedir?** | Google Flow için hem CLI (`gflow`) hem de MCP sunucusu (`gflow mcp run`, `gflow serve`) olan tek bir Python paketi |
| **Ajan yüzeyi** | stdio ve Streamable HTTP üzerinden **48 MCP aracı** artı kaynaklar ve istemler; [resmî MCP Kayıt Defterinde](https://registry.modelcontextprotocol.io/) `io.github.ffroliva/gflow-cli` olarak listelenmiştir |
| **Terminal yüzeyi** | Çoğu `--json` çıktılı, tipli çıkış kodlarına sahip 70+ komut; `gflow --help --json` ajanlar için tüm ağacı yazdırır |
| **Video modelleri** | Veo 3.1 Lite ve Omni 1.2 Flash (15 saniyeye kadar, 7 referans görsele kadar) |
| **Görsel modelleri** | Nano Banana 2.1, Nano Banana 2 Lite, Nano Banana 3 |
| **Uyumluluk** | Claude Code (eklenti), Claude Desktop, Cursor, VS Code, Codex, herhangi bir MCP istemcisi, kabuk betikleri ve CI |
| **Maliyet** | Ücretsiz ve MIT lisanslıdır. Video kendi Flow kredilerinizi harcar; görseller kredi harcamaz (günlük görsel kotasından düşer) |
| **Olgunluk** | Sürümler [değişiklik günlüğünde](https://github.com/ffroliva/gflow-cli/blob/main/CHANGELOG.md) listelenir; v0.54.0'dan beri her sürüm yayımlanmadan önce gerçek Google Flow üzerinde canlı doğrulanır |

## gflow-cli neler yapabilir?

- **Video üretme**: Veo 3.1 ve Omni üzerinde metinden videoya, başlangıç ve bitiş kareli görselden videoya ve referanstan videoya (`gflow video t2v | i2v | r2v`, veya kipi sizin yerinize seçmesi için `gflow video generate`).
- **Uzun videolar yapma**: `gflow video extend --segments N` bir klibi kesintisiz birleştirmeyle Flow'un 8 saniye sınırının ötesine uzatır, `gflow video chain` çekimleri kareden kareye bağlar ve `gflow scene create` klipleri sunucu tarafında ücretsiz birleştirir.
- **Görsel üretme**: metinden görsele ve görselden görsele, çağrı başına 1–4 adet, 14 en-boy oranı (`gflow image t2i | i2i`); Flow'un açılır menüsü olmayan hesaplarda dokuz açılır menü oranı çıkış kodu 11 verir. Ücretli bir Google AI planıyla bir görseli katmanlara ayırın (`gflow image layers`) veya katmanlı bir SVG üretin (`gflow image svg`).
- **Karakter tutarlılığını koruma**: `gflow character create` yeniden kullanılabilir bir Flow Karakteri (yüz, vücut, ses) oluşturur ve istemlerde `@Name` olarak anılabilir.
- **Ölçek yükseltme (Upscale)**: Flow'un sunduğu öğelerde videoyu 4K, 1080p veya GIF'e; görselleri 2K'ya (Ultra planda 4K'ya) yükseltir.
- **Toplu işler ve işlem hatları çalıştırma**: bir satırın önceki satır üzerine inşa edilebildiği JSON toplu çalıştırmaları (`gflow run`), bir bildirimden çok sahneli filmler (`gflow movie run`) ve kalıcı Ajan Kipi brifingleri (`gflow instructions`).
- **İstemleri yeniden yazma**: `--tool creative-director` ve diğer iki yerleşik istem aracı (`reverse-engineer`, `storyboard`) veya kendi araçlarınız ([TOOLS](docs/TOOLS.md)).
- **Harcama ve medyayı takip etme**: Veo kredi bakiyesi (`gflow credits`), yerel medya kataloğu (`gflow data`), sağlık kontrolü (`gflow doctor`), yerel bir olay paketinden taslağı hazırlanan hata raporu (`gflow feedback`) ve S3, MinIO veya Google Cloud Storage'a çıktı.

Yoldaki özellikler [#1367](https://github.com/ffroliva/gflow-cli/issues/1367) altında izlenir.

## Windows, macOS veya Linux’ta gflow-cli nasıl kurulur?

Sihirbazı içeren kararlı sürümlerde Google Flow CLI’ı `uv` ile yükleyip kurulumu başlatabilirsiniz.

```bash
uv tool install gflow-cli
gflow setup
```

Chrome’da Google hesabınıza giriş yapabilir ve MCP üzerinden bağlamak istediğiniz yapay zekâ asistanlarını seçebilirsiniz. Her iki adımı da Enter tuşuyla atlayabilirsiniz. Kurulumu dilediğiniz zaman yeniden çalıştırabilirsiniz. Kurulum Flow kredisi harcamaz.

uv yüklü değilse [son kararlı sürümün](https://github.com/ffroliva/gflow-cli/releases/latest) `INSTALL.md` dosyasındaki PowerShell veya Bash komutunu kullanın. Komut, betiği çalıştırmadan önce sağlama toplamını doğrular. Dosya veya `gflow setup` komutu yoksa aşağıdaki elle kurulum adımlarını izleyin.

CI ortamında `gflow setup --non-interactive` yalnızca tanılama yapar. Çıkış kodu 33, `gflow doctor` komutunun eksik profil gibi kontrol edilmesi gereken bir durum bulduğunu gösterir. [Kurulum ve sorun giderme](https://ffroliva.github.io/gflow-cli/docs/installation/)

## Claude Code, Cursor veya Codex'i Google Flow'a nasıl bağlarım?

`gflow-cli` kurun, bir kez oturum açın, ardından MCP sunucusunu istemcinize kaydedin.

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

| İstemci | Tek adım |
|---|---|
| **Claude Code** | `/plugin marketplace add ffroliva/gflow-cli` ardından `/plugin install gflow@gflow-cli` (MCP sunucusu ile `gflow-cli` ve `video-production` becerilerini ekler) |
| **Claude Desktop** | `gflow mcp setup --target claude-desktop` |
| **Cursor** | `gflow mcp setup --target cursor` |
| **VS Code** | `gflow mcp setup --target vscode` |
| **Codex** | Beceriler: klondan `codex plugin marketplace add .` ardından `codex plugin add gflow@gflow-cli`; MCP: `gflow mcp setup --target codex` |
| **Herhangi bir MCP istemcisi** | komut `uvx`, argümanlar `gflow-cli mcp run`; veya `/mcp` üzerinde Streamable HTTP için `gflow serve` |
| **OpenAI SDK kodu** | `gflow serve`, ardından `base_url="http://127.0.0.1:8000/v1"`: Flow görsel modelleriyle `POST /v1/images/generations` ve `POST /v1/images/edits`, `b64_json` yanıtları ve `GET /v1/models` ([docs/MCP.md](docs/MCP.md#openai-compatible-image-endpoint)) |

Claude Code eklentisi, etkinleştirilmesi Veo kredilerinizi harcayabilecek bir sunucu başlattığı için varsayılan olarak kapalı gelir. Kesin bir güvence için kredi harcayan araçları hiç kaydetmeyen `gflow mcp run --no-spend` komutunu kaydedin. Tam kurulum: [docs/MCP.md](docs/MCP.md).

## 60 saniyelik hızlı başlangıç

**Kurmadan önce** şunlara sahip olduğunuzu kontrol edin:

- Python 3.12-3.14 (3.11 hâlâ çalışır ancak kullanımdan kaldırılıyor; `uv tool install` bunu indirir) ve [`uv`](https://docs.astral.sh/uv/getting-started/installation/);
- Google Chrome (varsayılan olarak başsız, reCAPTCHA belirtecini üretir ve oturum açmayı barındırır);
- yalnızca tek seferlik oturum açma ve hâlâ Flow'un arayüzünü süren komutlar için bir ekran ([BROWSER_MODES](docs/BROWSER_MODES.md));
- [Google'ın Flow sunduğu bir bölgede](https://support.google.com/flow/answer/16353544) Flow erişimine sahip bir Google hesabı.

PyPI, Chromium indirmesi veya Google'a doğrudan erişilemiyorsa önce [Behind a proxy or a package mirror](https://github.com/ffroliva/gflow-cli/blob/develop/docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror) bölümünü okuyun.

**macOS** (Apple Silicon ve Intel), **Windows** ve **Linux** (x86_64) ile uyumludur. Başsız belirteç üretimi ve doğrudan HTTP aktarımı Windows'ta ölçülmüştür; macOS ve Linux ölçülmemiştir.

```bash
# 1 · Kurulum (uv önerilir; alternatif: pip install gflow-cli)
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium     # tek seferlik, ~150 MB
# isteğe bağlı ekler: `voice tts` (Edge) için 'gflow-cli[tts]', `video chain`/`assemble`/`captions` için 'gflow-cli[chain]', `image pptx` için 'gflow-cli[pptx]'
# daha sonra: `gflow update` yerinde yükseltir (yeni bir sürüm çıktığında diğer komutlar bir bildirim gösterir)
# Windows pip kurulumunuz 0.99.0 veya daha eski mi? Önce bir kez elle yükseltin (#1298):
#   tüm gflow süreçlerini kapatın, ardından <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
#   (eklerinizi belirtimde koruyun, örn. "gflow-cli[patchright]", yoksa bağımlılık sürümleri geride kalır)
#   (--user kurulumu için: py -3.X -m pip install --user --upgrade gflow-cli; bkz. https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md#gflow-update)

# 2 · Kimlik doğrulama (tek seferlik, gerçek bir Chrome penceresi açar)
# Bir vekil sunucu (örn. Clash) arkasında mısınız? Önce GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897 ayarlayın; yansılar ve ayrıntılar: docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror
gflow auth login --browser chrome

# Oturumu kontrol et (kredi harcamaz)
gflow auth status
gflow credits user          # Veo kredi bakiyesi (doğrudan okuma açıkken ve kayıtlı oturum kabul edildiğinde tarayıcı açmaz; kredi harcamaz)
gflow capabilities          # gflow'un burada neleri çalıştırabileceği: yetenek başına yes/no/partial (Flow'a çağrı yapmaz)
gflow models list           # görsel ve video modelleri, takma adlar, süreler, canlı veya statik kaldırılma tarihleri (tarayıcı yok, harcama yok)
gflow doctor                # salt-okunur ön kontrol; çıkış kodu 33 çökme değil düzeltilecek bir şey bulduğu anlamına gelir
# Her hata Flow'un sizden ücret kesip kesmediğini ve sonraki adımı söyler: docs/ERRORS.md

# 3 · Üret
gflow image t2i "a hot air balloon over Tokyo at sunrise"
# veya:
gflow video t2v "Slow cinematic push-in on a sunlit forest clearing" --aspect 16:9
# veya yeniden kullanılabilir bir Karakter oluştur (yüz + vücut referansı); bir proje kimliği gerektirir:
# `gflow project create` bir proje oluşturur; `gflow project list` yerel katalogda kayıtlı projeleri gösterir
gflow character create --project <project-id> --name "Aria" --face-prompt "..." --body-prompt "..."
# veya kendi görsellerinizden bir tane kurun (ücretsiz; bkz. docs/USAGE.md, `gflow character create`):
gflow character create --project <project-id> --name "Aria" --image face.png --body-image body.png
```

Çıktılar `$GFLOW_CLI_OUTPUT_DIR` altına (varsayılan: platformunuzun İndirilenler klasöründe `gflow-cli`, genellikle `~/Downloads/gflow-cli`) kaydedilir veya [`GFLOW_CLI_STORAGE_URI`](docs/EXTERNAL_STORAGE.md) ile S3, MinIO ya da Google Cloud Storage'a yönlendirilebilir. Tarayıcı gerektiren her komut kendi tarayıcısını başlatır; bu yüzden ayrı komutlar sıcak bir oturumu paylaşmaz.

Tek bir sonucu belirli bir yola kaydetmek için `--out-file PATH` geçin (örneğin `gflow image t2i "..." --out-file hero.png`). Çıktı biçimini (`json|table|id`) seçmek için `-o/--output` kullanın. `-o` için biçim dışı argümanlar, `--out-file` kullanmanızı hatırlatarak çıkış kodu 2 ile hemen hata verir. Bkz. [USAGE](docs/USAGE.md#gflow-image-t2i).

Çıkış kodlarına göre dallanan betikler artık `GFLOW_CLI_EXIT_CODES=2` ayarlayarak kararlı çekirdek kodları (0 başarılı, 1 hata, 2 kullanım, 3 kimlik doğrulama, 130 kesildi) etkinleştirebilir. Bu sonraki bir sürümde varsayılan olacaktır. Bkz. [ERRORS: the stable core](docs/ERRORS.md#exit-codes-the-stable-core-opt-in-in-this-release).

> **Neden `--browser chrome`?** Profili gerçek bir Chrome profili olarak işaretleyen tek stratejidir ve sonraki üretim çalıştırmaları profili bu şekilde açar. Varsayılan `auto`, Chrome kurulu olduğunda bunu otomatik seçer — bkz. [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md).

> **Yerel bir klondan mı kuruyorsunuz?** `uv tool install <path>` komutu **`uv.lock` dosyasını yok sayar** ve bağımlılıkları `pyproject.toml` aralıklarından çözer; bu nedenle size bu projenin hiç test etmediği bir Playwright derlemesi verebilir. Playwright tarayıcı sürücüsünü içerir ve test edilmemiş bir alt sürüm üretimi sessizce kilitleyebilir. Kilitli sürümü açıkça belirtin:
>
> ```bash
> uv tool install --force --with playwright==1.66.0 .
> ```
>
> PyPI'dan kurulum (`uv tool install gflow-cli`) bundan etkilenmez — yayımlanan aralık üst sınırlıdır. Gerçekte hangi sürüme sahip olduğunuzu `uv tool run --from gflow-cli python -c "import importlib.metadata as m; print(m.version('playwright'))"` ile kontrol edin.

Sorun giderme ve çoklu hesap kurulumuyla tam 10 dakikalık rehber için **[USER_GUIDE: Journey 1](docs/USER_GUIDE.md#journey-1--first-time-setup-10-minutes)** belgesine bakın.

## gflow-cli hangi Google Flow modellerini destekler?

`gflow models list` kurulu sürümdeki tam listeyi yazdırır (`veo-lite-lp`, daha düşük öncelikli bir Veo 3.1 Lite dahil). `retires on` sütunu, kayıtlı bir oturum varsa kaldırılma tarihlerini Flow'un canlı model kataloğundan okur (sayfa açmadan, profil başına 24 saat önbellekli; yeniden okumak için `--refresh` geçin), yoksa tarayıcısız ve harcamasız olarak yerleşik statik tarihlere döner.

| Tür | Model | Takma Ad | Maks. süre / referans |
|---|---|---|---|
| Video | Omni 1.2 Flash | `omni-1.2` | 15 sn, 7 referans görsel |
| Video | Veo 3.1 Lite | `veo-lite` | 8 sn, 3 referans görsel |
| Görsel | Nano Banana 2.1 | `nano2` | 10 referans görsel |
| Görsel | Nano Banana 2 Lite | `nano2-lite` | 3 referans görsel |
| Görsel | Nano Banana 3 | `nano3` | 14 referans görsel |

Flow; Omni 1.1 Flash, Veo 3.1 Fast, Veo 3.1 Quality, Nano Banana Pro ve Imagen 4 modellerini kaldırdı. gflow bunları göndermeden önce reddeder ve yerine kullanılacak modeli belirtir ([bilinen sorun](KNOWN_ISSUES.md#models-flow-has-retired)). Nano Banana Pro, `--provider gemini` ile kullanılmaya devam eder.

Videolar 16:9 ve 9:16; görseller 16:9, 4:3, 1:1, 3:4, 9:16 ve ayrıca Flow'un 9 açılır menü en-boy oranında (`flow.google.com` üzerinde 8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5) üretilir. Hesabınızın hangi modelleri ve süreleri gördüğü Flow planınıza bağlıdır; `gflow capabilities` bu kurulumun neleri sürebileceğini raporlar.

## gflow-cli Flow kredilerimi ve hesabımı nasıl korur?

- **Yalnızca video kredi harcar.** Görsel üretimi kredi harcamaz (günlük görsel kotasından düşer) ve Sahne birleştirme ücretsizdir.
- **Harcama yapamayan sunucu.** `gflow mcp run --no-spend` kredi harcayan araçları asla kaydetmez; böylece bir ajan bunları hiç çağıramaz.
- **Çok klipli çalıştırmalarda onay öncesi maliyet.** `video chain`, `video extend` ve `movie run` hiçbir şey göndermeden planı göstermek için `--dry-run` alır; `chain` ve `extend` harcama öncesi sorar.
- **Asla iki kez faturalandırılmaz.** Ücretli bir istek bir kez gönderilir ve otomatik olarak yeniden denenmez; `gflow run --resume` bir satırı yalnızca yazdığı tüm dosyalar hâlâ duruyor ve yerel katalogla eşleşiyorsa atlar; diğer satırları yeniden üretir.
- **Her hata ücret kesilip kesilmediğini söyler.** gflow'un yükselttiği hatalar hem CLI'ın `--json` çıktısında hem de MCP yanıtlarında `charged: yes | no | maybe` ve neredeyse her durumda bir `next_action` (`retry`, `reauth`, `reconcile`, `fix_input`) taşır ([ERRORS](docs/ERRORS.md)). Tek istisna: CLI'ın `media trash` onay hatasında `next_action` yoktur (MCP karşılığı `fix_input` döndürür). MCP şemasının gflow çalışmadan önce reddettiği bir çağrı, MCP SDK'sının kendi hatasını alır.
- **Tempolu çalışır, kendini gizlemez.** gflow gönderimlerini tempolu yapar ve hâlâ Flow'un arayüzünü süren komutlar rastgeleleştirilmiş etkileşim zamanlaması kullanır. Başsız tarayıcı kendini `HeadlessChrome` olarak tanıtır. IP rotasyonu yapmaz, siz ayarlamadıkça vekil sunucu kullanmaz ve varsayılan olarak parmak izi taklidi yapmaz ([ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md)).
- **Açıkça hata verir.** Flow arayüzü değiştiğinde tahmin yürütmek yerine belirgin bir çıkış koduyla durur (seçici kayması çıkış kodu 23'tür).

## gflow-cli diğer Google Flow otomasyon araçlarıyla nasıl karşılaştırılır?

Her projenin kendi README dosyasından 2026-11-25 tarihinde karşılaştırılmıştır. "—" o README'de belirtilmediği anlamına gelir.

| | gflow-cli | [GTAI-1/flow-mcp](https://github.com/GTAI-1/flow-mcp) | [ByteLandTechnology/flow-mcp](https://github.com/ByteLandTechnology/flow-mcp) | [kodelyx/flow-agent](https://github.com/kodelyx/flow-agent) | [swissmarley/gflow-cli](https://github.com/swissmarley/gflow-cli) | [crisng95/flowkit](https://github.com/crisng95/flowkit) |
|---|---|---|---|---|---|---|
| Yüzeyler | CLI ve MCP sunucusu (48 araç), eşlik CI'da zorunlu | MCP sunucusu, yerel web paneli | MCP sunucusu | CLI, MCP sunucusu (5 araç), OpenAI uyumlu REST API | CLI | Chrome uzantısı, yerel REST API, panolar |
| Kurulum | `uv tool install gflow-cli` (PyPI) | git clone, npm build | npm, ikili dosyalar | klon, `pip install -e`, paketlenmemiş Chrome uzantısı, köprü süreci | npm | git clone, paketlenmemiş uzantıyı yükleme |
| Resmî MCP Kayıt Defteri | Evet | — | — | — | MCP yok | MCP yok |
| HTTP üzerinden MCP | Evet (`gflow serve`) | — | — | SSE (kendi `docs/MCP_GUIDE.md` belgesine göre) | MCP yok | MCP yok |
| macOS / Windows / Linux | Üçü de | macOS, Windows | Üçü de | — | — | macOS, Linux; Windows'ta WSL veya Git Bash ile |
| Lisans | MIT | — | MIT | MIT (README; depoda lisans dosyası yok) | MIT | MIT |
| Video, görsel, başlangıç/bitiş kareleri, referanslar | Evet | Evet | Evet | Metinden ve görselden videoya, metinden görsele | Evet | Evet |
| 8 sn ötesine uzatma | Evet | Evet | Evet | — | Evet (148 sn'ye kadar) | — |
| Karakterler | Evet | Evet, düzenlemeyle | Evet, düzenlemeyle | — | Evet | Evet |
| Ölçek yükseltme (Upscale) | Video 4K/1080p, görsel 2K/4K | 1080p, 2K | — | — | 2K, 4K | Görsel 2K/4K dışa aktarma; video upscale aktarılmamış |
| OpenAI uyumlu API | Görseller (`gflow serve` üzerinde `POST /v1/images/generations` ve `/v1/images/edits`); video planlandı ([#1365](https://github.com/ffroliva/gflow-cli/issues/1365)) | — | — | Evet | — | — |
| Google hesapları arasında kredi havuzu | Hayır (çağrı başına tek profil; `gflow auth use` ile geçiş) | — | — | Evet | — | — |
| Ajanlar için harcama kilidi (`--no-spend`) | Evet | — | — | — | — | — |
| Her hatada `charged` alanı | Evet | — | — | — | — | — |
| Çağrı başına kredi sınırı | Evet (`--max-credits`, Flow'un kendi teklifinden okunur) | Evet (`max_credits`) | — | — | — | — |
| Videodan videoya düzenleme | Evet (`video edit`, flow.google.com; 5 referansa kadar yerel dosya veya klip) | Evet | Evet | — | — | — |
| Anlatım sesi | Evet (voice tts: edge-tts, Gemini veya ElevenLabs sesleri) | Evet | — | — | — | Evet |
| Altyazılar | Evet (`video captions`, `.srt` dışa aktarma) | Evet | — | — | — | — |
| Klipleri birleştirme | Evet, sunucu tarafında (`scene create`) veya müzik ve seslendirmeyle yerelde (`video assemble`) | Evet, müzik ve seslendirmeyle | — | — | Evet (scene) | Evet, müzik ve anlatımla |
| Toplu ajan kipi görsel yığını | Planlandı ([#1361](https://github.com/ffroliva/gflow-cli/issues/1361)) | Evet | — | — | — | — |
| Web kontrol paneli | Planlandı ([#1364](https://github.com/ffroliva/gflow-cli/issues/1364)) | Evet | — | — | — | Evet |
| Makine tarafından okunabilir öz-tanımlama | `capabilities`, `--help --json`, `models`, `llms.txt`, ajan becerileri | — | — | — | — | Ajan becerileri |
| Her sürümde gerçek Flow'a karşı canlı doğrulama | Evet (v0.54.0'dan beri) | — | — | — | — | — |

Planlanan öğelerin tam listesi [#1367](https://github.com/ffroliva/gflow-cli/issues/1367) altındadır. Bir hücredeki düzeltmeler için issue veya pull request açabilirsiniz.

## Sıkça Sorulan Sorular

### gflow-cli resmî bir Google aracı mı?

Hayır. Kendi oturum açmış Google Flow oturumunuzu yöneten bağımsız, MIT lisanslı bir projedir.

### Bu, npm veya JSR'deki gflow-cli paketi mi?

Hayır. npm ve JSR'deki Node.js paketleri dahil başka projeler de bu adı kullanır. Bu gflow-cli, PyPI'daki Python paketidir; [github.com/ffroliva/gflow-cli](https://github.com/ffroliva/gflow-cli) adresinde sürdürülür ve MCP Kayıt Defterinde `io.github.ffroliva/gflow-cli` olarak listelenir.

### Gemini veya Vertex AI API anahtarına ihtiyacım var mı?

Hayır. gflow-cli varsayılan olarak kullandıkça öde API'sini değil, Google hesabınızın Flow erişimini ve Flow kredilerini kullanır. İsteğe bağlı olarak [`image t2i` / `i2i --provider gemini`](docs/USAGE.md#images-through-the-gemini-api) kendi Gemini API anahtarınızı kullanır; ücreti Google faturalandırır.

### Ücretli mi?

Araç ücretsizdir. Video üretimi Flow kredilerinizi harcar; görsel üretimi kredi harcamaz ancak günlük görsel kotasından düşer.

### Bir yapay zekâ ajanı bana sormadan kredilerimi harcayabilir mi?

`gflow mcp run --no-spend` ile kaydettiğinizde hayır: kredi harcayan araçlar hiç kaydedilmez. Claude Code eklentisi de varsayılan olarak kapalı gelir.

### Başsız (headless) veya bir sunucuda çalışır mı?

Büyük ölçüde evet. Oturum açma bir kez ekran gerektirir. Ondan sonra ölçülmüş görsel ve video biçimleri reCAPTCHA belirtecini başsız bir Chrome'da üretir ve görünür bir pencere olmadan doğrudan HTTP üzerinden Flow'a gider. Hâlâ Flow'un arayüzünü süren komutlar (örneğin `video edit`, `character create`, birden fazla referanslı `video r2v`) pencereli bir tarayıcı açar ve ekran gerektirir (`video extend`, `media trash`/`restore`, tek yerel referanslı `image i2i`, 720p ve 270p video dışa aktarmaları, açıkça belirtilmiş ölçülmüş bir anahtarın kredi sınırlı metinden videoya üretimi, tek yerel görselden referanstan videoya ve düz bir `movie run` de arayüzü sürer, ancak başsız); Linux sunucusunda bu Xvfb demektir. Komut başına liste [BROWSER_MODES](docs/BROWSER_MODES.md) belgesindedir; macOS, Linux ve Flow'un labs.google üzerinden hizmet verdiği hesaplar ölçülmemiştir (bkz. [Mimari](#mimari-ve-mevcut-sınırlamalar)).

### `labs.google` yanında `flow.google.com` ile de çalışır mı?

Evet. Her iki Flow ön yüzünü de destekler ve Flow'un hesabınız için sunduğu sunucuya göre sürücüyü seçer. `flow.google.com` üzerinde yerel dosyalardan metinden videoya, görselden videoya ve referanstan videoya üretimi destekler. Ayrıca Nano Banana görsel üretimini, tek segmentli uzatmayı, görsel ve video ölçek yükseltmeyi ve `@Name` ile karakterleri destekler. Henüz aktarılmamış özellikler labs sürücüsünü kullanmaya devam eder ([Mimari](#mimari-ve-mevcut-sınırlamalar)).

### Hangi Python sürümü gerekir?

Python 3.12-3.14. 3.11 kullanımdan kaldırılıyor, 3.15 henüz desteklenmiyor. `uv tool install gflow-cli` bunu sizin yerinize yönetir.

### Bir Google Flow API'si var mı?

Google herkese açık bir Flow API'si yayımlamaz. gflow-cli kendi oturum açmış Flow oturumunuzu yönetir ve bunu bir komut satırı aracı, MCP araçları ve OpenAI uyumlu bir görsel uç noktası (`gflow serve`: `POST /v1/images/generations`, `/v1/images/edits`, `GET /v1/models`) olarak sunar.

### Bir Veo 3 CLI var mı?

Evet. `gflow video t2v`, `i2v` ve `r2v` terminalden Veo 3.1 videosu üretir ve aynı işlemler MCP araçları olarak da sunulur. Omni modelleri de aynı komutları kullanır.

### Google Flow nerelerde kullanılabilir?

Google, desteklenen ülke ve bölgeleri [Where you can use Google Flow](https://support.google.com/flow/answer/16353544) sayfasında listeler. gflow-cli bölgesel erişim sağlamaz. Ağınız bir vekil sunucu veya paket yansısı gerektiriyorsa bkz. [Behind a proxy or a package mirror](https://github.com/ffroliva/gflow-cli/blob/develop/docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror).


## gflow-cli ile yapıldı: konuşan bir avatar

[![gflow-cli ile yapılmış bir Google Flow avatarı olan Avalyn: YouTube'da izleyin](https://img.youtube.com/vi/4In3FZYw5S4/maxresdefault.jpg)](https://youtu.be/4In3FZYw5S4)

Avalyn, üç kamera açısından üç replik söyleyen tek ve tutarlı bir karakterdir. Her çekim, Flow arayüzünde hiç tıklama olmadan gflow-cli ile Google Flow üzerinde üretildi (portre için Nano Banana 2, çekimler için Veo Omni 1.2 Flash): sesi olan bir karakter, üç referanstan videoya çekim, her çekim için bir dudak senkronu kontrolü ve bunları birleştirmek için `gflow video assemble`. TV grafikleri bir [Remotion kompozisyonudur](https://github.com/ffroliva/gflow-cli-remotion).

**Kendiniz yapın:** [avatar video tarifi](docs/AVATAR_VIDEO_RECIPE.md) gereksinimleri, motorları ve tüm komutları listeler; [`examples/avatar-video/`](examples/avatar-video/) ise istemleri ve bunu baştan sona çalıştıran bir betiği içerir (en fazla 48 Flow kredisi). Betik, `SKIP_QA` ayarlanmadıkça dudak senkronunu kontrol eder, sözleri kontrol etmez: kurguyu yayımlamadan önce her çekimi izleyin.

## Örnekler

Tek komut girer, gerçek Flow çıktısı döner. Sol: kütüphanenizde fotogerçekçi bir sahne üreten `gflow image t2i`. Sağ: kareden kareye dönüşüm.

![gflow-cli örnekleri: metinden görsele üretim ve öncesi/sonrası kare dönüşümü](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/examples.webp)

## Demo

![gflow image t2i tek bir 9:16 istemi çalıştırır, structlog çıktısını akıtır ve diske bir PNG yazar](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/example-run.gif)

Oturum açmış bir Flow profiline karşı tek bir `gflow image t2i "..." --aspect 9:16 --model nano2` çağrısı. Terminal, çalıştırmanın `structlog` JSON çıktısını akıtır ve ardından yazılan PNG dosyasını listeler. Chrome yalnızca reCAPTCHA belirtecini üretmek için başsız başlar; isteğin kendisi Flow'a doğrudan HTTP üzerinden gider, bu yüzden hiçbir tarayıcı penceresi açılmaz.

Kaydı [`scripts/record_demo.ps1`](scripts/record_demo.ps1) ile yeniden oluşturabilirsiniz (Windows, OBS, ffmpeg, gifski). Yan yana bölünmüş ekran dahil daha fazla biçim: **[docs/DEMOS.md](docs/DEMOS.md)**.

## Belgeler

[**docs/INDEX.md**](docs/INDEX.md) ana yönlendirme katmanıdır. Hızlı bağlantılar:

**Kullanım verileri:** gflow yerel kullanım sayaçlarını saklar ve etkileşimli bir bildirimden (AB/AEA'da açık onaydan) sonra haftalık toplamları kimlik tanımlayıcısı olmadan yükler. Bkz. [gizlilik bildirimi](docs/TELEMETRY.md) ve [nasıl kapatılır](docs/TELEMETRY.md#turn-usage-uploads-off-or-on).

| Konu | Okuma |
|---|---|
| 🎯 **Başlarken** | [Kullanıcı Kılavuzu](docs/USER_GUIDE.md) · [Kullanım](docs/USAGE.md) · [Yapılandırma](docs/CONFIGURATION.md) |
| **Depolama ve katalog** | [Harici Depolama](docs/EXTERNAL_STORAGE.md) · [Veri Katmanı](docs/DATA_LAYER.md) |
| 🎭 **Karakterler** | [Karakterler](docs/CHARACTER.md), yeniden kullanılabilir özneler (`gflow character`) |
| 🤖 **Ajan ve otomasyon** | [Talimatlar](docs/INSTRUCTIONS.md) (`gflow instructions`, kalıcı brifing kartları) · [Film](docs/MOVIE.md) (`gflow movie`, çok sahneli manifest dosyaları) · [Araçlar](docs/TOOLS.md) (`--tool`, istem yeniden yazma) · [MCP sunucusu](docs/MCP.md) (`gflow mcp run` / `gflow serve`) |
| 🔐 **Kimlik doğrulama ve oturumlar** | [Kimlik Doğrulama](docs/AUTHENTICATION.md) · [Bilinen sorunlar](KNOWN_ISSUES.md) |
| 📣 **Nereden kurulur?** | [Pazar Yerleri](docs/MARKETPLACES.md) (her kanal ve gerçekte ne sunduğu) · [Kapsayıcı](docs/CONTAINER.md) (imajın neden iç gözlem yapabildiği ama üretim yapamadığı) |
| 🏗️ **İç yapı** | [Mimari](docs/ARCHITECTURE.md) · [Güvenlik](docs/SECURITY.md) · [Kullanım verisi bildirimi](docs/TELEMETRY.md) · [Hata Ayıklama](docs/DEBUGGING.md) |
| 📦 **Sürümler** | [Değişiklik Günlüğü](CHANGELOG.md) · [Yol Haritası](ROADMAP.md) · [Sürüm protokolü](RELEASE.md) · [Proje durumu](docs/PROJECT_STATUS.md) |
| 🤝 **Katkıda bulunma** | [Katkıda Bulunma](CONTRIBUTING.md) · [Geliştirme](docs/DEVELOPMENT.md) · [GitHub iş akışı](docs/GITHUB.md) |

## Yapay zekâ ajanları ve LLM'ler için

gflow-cli dört ajan giriş noktası sunar. Aracınızın ilk okuduğunu seçin.

| Dosya | Hedef Kitle | Araçlar |
|---|---|---|
| [**AGENTS.md**](AGENTS.md) | Evrensel kodlama ajanı spesifikasyonu | Cursor · Codex · Aider · Antigravity · Jules · Devin · Windsurf · Zed · Warp · opencode · Copilot |
| [**CLAUDE.md**](CLAUDE.md) | Claude Code'un otomatik yüklenen belleği | Claude Code |
| [**llms.txt**](llms.txt) | LLM tarafından okunabilir özet (`llmstxt.org` biçimi) | Modeli hazırlamak için ChatGPT, Claude veya Gemini'ye yapıştırın |
| [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | Claude Code Becerisi | `~/.claude/skills/` içine sembolik bağlantı oluşturun |

Bir ajan tüm komut ağacını CLI'ın kendisinden de okuyabilir: `gflow --help --json`. Oturum başına bir kez `gflow docs overview` okumalıdır (MCP sunucusu aynı özeti başlatma talimatı olarak gönderir); MCP istemcileri yayımlanan her sayfayı (veya tek tek `##` bölümlerini) `gflow://docs`, `gflow://docs/{topic}` ve `gflow://docs/{topic}/{section}` kaynakları olarak okur ve her hatanın `docs` üyesi sıradaki okunacak konuyu adlandırır.

Bir MCP istemcisi bağlamak için bkz. [Claude Code, Cursor veya Codex'i Google Flow'a nasıl bağlarım?](#claude-code-cursor-veya-codexi-google-flowa-nasıl-bağlarım)

Herhangi bir ajanı tek satırda hazırlayın. Şunu seçtiğiniz ajana yapıştırın:

> *"Read [AGENTS.md](https://github.com/ffroliva/gflow-cli/blob/main/AGENTS.md) and [docs/INDEX.md](https://github.com/ffroliva/gflow-cli/blob/main/docs/INDEX.md), then help me with my Flow batch."*

## Mimari ve mevcut sınırlamalar

```text
gflow CLI / MCP server
   ├─ measured shapes ─→ headless Chrome mints the reCAPTCHA token ─→ direct HTTP ─→ Flow
   └─ other surfaces  ─→ headed Chrome drives Flow's interface (ui_automation)    ─→ Flow
```

**Mevcut aktarım:** ölçülmüş istek biçimleri için gflow-cli, Chrome'u yalnızca reCAPTCHA belirtecini üretmek üzere başsız başlatır ve isteği Flow'a doğrudan HTTP üzerinden gönderir: metinden görsele, ölçülmüş bir görsel referans biçimiyle veya tek bir kayıtlı karakterle görselden görsele, `gflow run` komutunun referans taşımayan görsel satırları, ölçülmüş ayarlarda metinden videoya, yerel bir başlangıç karesinden görselden videoya, 1080p video ölçek yükseltme ve 2K görsel ölçek yükseltme. `gflow serve` ve `gflow mcp run` aynı kuralları izler. Flow bazı gönderimleri faturalandırmadan olağandışı etkinlik olarak reddeder; böyle bir ret, yeni bir başsız tarayıcı sürecinden bir kez yeniden denenir (`auto` altında görsel ölçek yükseltmede pencereli bir süreçten). `GFLOW_CLI_BROWSER_VISIBILITY` (`auto`, `headless`, `headed`; varsayılan `auto`) veya `--browser-visibility headed` pencereyi gösterir. Komut başına liste [BROWSER_MODES](docs/BROWSER_MODES.md) belgesindedir; kanıt [doğrudan video ve başsız belirteç üretimi spike'ıdır](https://github.com/ffroliva/gflow-cli/blob/main/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md) ([#1371](https://github.com/ffroliva/gflow-cli/issues/1371)). Ürünün v0.108.0 öncesinde nasıl çalıştığı tek bir yerde kayıtlıdır: [ARCHITECTURE § Before v0.108.0](docs/ARCHITECTURE.md#before-v01080-a-headed-browser-for-generation).

**İki Flow ön yüzü:** Google hesapları `labs.google` adresinden `flow.google.com` adresine taşıyor ([#639](https://github.com/ffroliva/gflow-cli/issues/639)). Aynı üründür; farklı bir bileşen araç takımı ve aktarım protokolü (`aisandbox-pa` yerine `batchexecute`) kullanır. Aktarılan sürücü şunları kapsar:

- metinden videoya, yerel başlangıç/bitiş karelerinden veya aynı `--project` içinde kataloglanmış açıklamalı görsel UUID'lerinden görselden videoya ve yerel dosyalardan referanstan videoya;
- yerel dosyalardan metinden görsele ve görselden görsele;
- tek segmentli `video extend`.

Görsel üretimi Nano Banana 2.1 (`nano2`, [#958](https://github.com/ffroliva/gflow-cli/issues/958)), 2 Lite ve 3 (`nano3`, [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)) modellerini destekler. Beş klasik en-boy oranını (16:9, 4:3, 1:1, 3:4, 9:16), ayrıca dokuz ek açılır menü en-boy oranını (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5, [#1967](https://github.com/ffroliva/gflow-cli/issues/1967); arayüz üzerinden yönlendirilir ve Flow'un açılır menüsü olmayan hesaplarda çıkış kodu 11 ile reddedilir) ve 1–4 adet aralığını destekler. Aktarım sınırında mevcut bir proje gereklidir. Görseller `@Name` ile bir karakteri etiketleyebilir. Referanstan videoya üretim, `--reference-entity` ve `--reference-entity-name` ile adlandırılmış bir karakter alır ([#723](https://github.com/ffroliva/gflow-cli/issues/723)). Yalnızca **agent-only** oluşturucunun sunulduğu bir hesap ([#799](https://github.com/ffroliva/gflow-cli/issues/799)) yalnızca metinden görsele ve metinden videoya erişebilir. Bir görsel `--ref <uuid>` ([#995](https://github.com/ffroliva/gflow-cli/issues/995)) veya video `i2v` `--initial-frame` / `--end-frame <uuid>` ([#1542](https://github.com/ffroliva/gflow-cli/issues/1542); açıklama #2280'den beri isteğe bağlı), katalog onu aynı `--project` içinde kayıtlı bir Flow açıklamasıyla tuttuğunda yükleme olmadan yerinde bağlanır. Başka bir projeden veya gflow'un hiç kataloglamadığı görsel `--ref <uuid>` değerleri yalnızca kimlikle doğrudan HTTP üzerinden gönderilebilir: varsayılan `nano2` modeliyle beş klasik ölçülmüş en-boy oranından birinde (16:9, 4:3, 1:1, 3:4, 9:16) tek referans ya da 9:16 ve adet 1 ile en fazla 4 açıklamalı referans; `nano3` ile 3:4 ve adet 1'de 2 ila 5 açıklamalı referans; `nano2-lite` veya `nano3` ile yalnızca 9:16 ve adet 1'de tek referans, `--thinking-level` olmadan ([#933](https://github.com/ffroliva/gflow-cli/issues/933), [#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)). Açılır menü oranında böyle bir UUID reddedilir (çıkış 36).

Şunlar aktarılana kadar labs sürücüsünü kullanmaya devam eder: diğer UUID medya referansları, adı olmayan varlık kimliği, talimatlar ve matrisin geri kalanı (`GFLOW_CLI_FLOW_HOST`, bkz. [CONFIGURATION](docs/CONFIGURATION.md#gflow_cli_flow_host)).

**Kalan sınırlamalar.**

- Tek seferlik `auth login` etkileşimlidir ve ekran gerektirir.
- Tek yerel görselin ötesinde referanstan videoya, `video edit`, bitiş kareli görselden videoya, doğrudan yolun kapsamadığı kliplerin 1080p ölçek yükseltmesi, `scene create`, `character create`, `instructions`, karakterli veya talimat kartlı `movie run` ve açıkça belirtilmiş ölçülmüş bir anahtarın metinden videoya üretimi dışındaki kredi sınırlı (`--max-credits`, MCP `max_credits`) tüm diğer video çalıştırmaları hâlâ pencereli bir tarayıcıda Flow'un arayüzünü sürer; flow.google.com üzerindeki `video extend` arayüzü başsız sürer, `media trash`/`restore` tarayıcısız veya başsız bir tarayıcıda çalışır, mevcut bir projede tek yerel `--ref` dosyasından görselden görsele, istek aksi halde doğrudan gidecekse başsız çalışır, tek yerel görselden referanstan videoya ve düz bir `movie run` başsız çalışır ve 720p, GIF ve (ölçülmemiş) 4K video ölçek yükseltmeleri başsız çalışır. Her arayüz yüzeyi [#1554](https://github.com/ffroliva/gflow-cli/issues/1554) içinde başsız ölçülmüştür; pencereli kalanların kanıtı [BROWSER_MODES](docs/BROWSER_MODES.md) belgesindedir.
- Ölçülmemiş istek biçimleri arayüz yoluna döner.
- Başsız belirteç üretimi yalnızca Windows'ta, flow.google.com sunulan hesaplarda ölçülmüştür. macOS, Linux ve Flow'un labs.google üzerinden hizmet verdiği hesaplar ölçülmemiştir.
- Başsız tarayıcı kendini `HeadlessChrome` olarak tanıtır. Bu bir gizlenme tekniği değildir ve Google ileride ona farklı davranabilir.

## Proje durumu

**Beta.** Bu özellikler `ui_automation` üzerinde uçtan uca çalışır:

- görseller: t2i, i2i, yükleme, ölçek yükseltme ve toplu işlem;
- video: t2v, i2v, r2v, zincirleme, uzatma ve ölçek yükseltme;
- girdilerden kipi seçen `image generate` ve `video generate`;
- altı modelli bir video seçici (Veo 3.1 ve Omni), artı `--duration` ve `--count`.

Tekli üretimlerin ötesinde:

- `gflow movie` çok sahneli manifest dosyalarını işler;
- `gflow instructions` kalıcı Ajan Kipi brifing kartlarını yönetir (kredisiz);
- `gflow character` yeniden kullanılabilir özneleri yönetir;
- `gflow scene` kredisiz sunucu tarafı birleştirme yapar;
- `--tool` istem yeniden yazma araçlarını uygular.

Bir MCP sunucusu (stdio için `gflow mcp run`, Streamable HTTP için `gflow serve`) temel yüzeyi yapay zekâ ajanlarına sunar. CI tarafından zorunlu tutulan bir CLI↔MCP eşlik sözleşmesi iki yüzeyi uyumlu tutar.

Tüm kilometre taşı geçmişi [CHANGELOG.md](CHANGELOG.md) içindedir. Projenin nereye gittiği: [ROADMAP.md](ROADMAP.md).

## gflow-cli'ı destekleyin

`gflow-cli` tek kişi tarafından sürdürülmektedir. Her sürüm gerçek yapay zekâ kredileri harcanarak gerçek Google Flow üzerinde doğrulanır. Sponsorluklar bu doğrulama maliyetini karşılar.

[![Sponsor $5 one-time](https://img.shields.io/badge/☕_sponsor-$5_one--time-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amount=5)
[![Sponsor $5 a month](https://img.shields.io/badge/💖_sponsor-$5_a_month-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=monthly&amount=5)

İşinizde gflow-cli'a mı güveniyorsunuz, yoksa kullanıcılarına ulaşmak mı istiyorsunuz? Şirketler burada her biri izlenen bir bağlantıya sahip öne çıkan bir banner veya sponsor satırı için sponsor olabilir. Ayrıntılar: [docs/SPONSORS.md](docs/SPONSORS.md).

Çatalınızda gflow-cli'ı yamaladınız mı? Lütfen bir [issue](https://github.com/ffroliva/gflow-cli/issues) veya pull request açın — yukarı akışa giren bir düzeltme herkese yardımcı olur.

### Onur listesi

Güncel sponsor listesi [İngilizce README](README.md#hall-of-fame) ve [docs/SPONSORS.md](docs/SPONSORS.md) içindedir. Her herkese açık sponsor orada listelenir. <a href="https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amp;amount=5">Listeye katılmak ister misiniz?</a>

## Lisans ve yasal bilgilendirme

[MIT Lisansı](LICENSE) © 2026 Flavio Oliva (`ffroliva`). MIT lisansı yalnızca `gflow-cli` kodunu kapsar. Flow, Veo model çıktıları veya herhangi bir Google servisi üzerinde hiçbir hak vermez. Üretimleriniz Google'ın kendi koşullarına (Labs Ek Koşulları ve plana özgü abonelik koşulları) tabidir. Bkz. [DISCLAIMER](DISCLAIMER.md).

## Teşekkürler

- [`edge-tts`](https://github.com/rany2/edge-tts), özel bulut API'leri üzerindeki topluluk SDK'ları için tasarım ilhamı.
- [`googleapis/python-genai`](https://github.com/googleapis/python-genai), gelecekteki bir sağlayıcı sürümünün takma ad verebileceği resmî Veo SDK'sı.
- [Keysight, *Google Labs – Flow AI with Veo3: A Network Traffic Analysis*](https://www.keysight.com/blogs/en/tech/nwvs/2025/08/04/google-flow-ai-har-analysis), rota desenlerini doğrulamaya yardımcı olan bağımsız bir yakalama analizi.

---

## İstatistikler

[![GitHub stars](https://img.shields.io/github/stars/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/network/members)
[![GitHub watchers](https://img.shields.io/github/watchers/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/watchers)
[![GitHub issues](https://img.shields.io/github/issues/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/issues)
[![GitHub pull requests](https://img.shields.io/github/issues-pr/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/pulls)
[![GitHub last commit](https://img.shields.io/github/last-commit/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/commits/main)
[![GitHub repo size](https://img.shields.io/github/repo-size/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)

### Proje kalitesi

[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ffroliva_gflow-cli)
[![Release](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml)
[![Type checked: pyright](https://img.shields.io/badge/type%20checked-pyright-blue.svg)](https://github.com/microsoft/pyright)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Tests: TDD](https://img.shields.io/badge/tests-TDD-brightgreen.svg)](CONTRIBUTING.md)
[![Platforms: macOS · Windows · Linux](https://img.shields.io/badge/platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-lightgrey.svg)](docs/CONFIGURATION.md)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1f6feb.svg)](https://deepwiki.com/ffroliva/gflow-cli)

### Yıldız geçmişi

Yıldız geçmişi grafiği, grafik belirtecinin izlendiği tek yer olan [İngilizce README](README.md#star-history) içindedir.

`gflow-cli` size zaman kazandırıyorsa lütfen depoya ⭐ yıldız verin. Projeyi desteklemenin en ucuz yoludur.
