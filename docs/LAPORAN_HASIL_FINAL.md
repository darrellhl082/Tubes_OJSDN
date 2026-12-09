# Laporan Akhir: Energy-Aware Routing dengan Micro-Agent Q-Learning

**Tanggal:** 10 Desember 2026  
**Cakupan:** perbandingan Always-On, Central Greedy, dan Micro-Agent pada batch trafik standar dan random stress.  
**Status data:** kedua batch utama lengkap dan diaudit. Tidak ada eksperimen baru yang dijalankan untuk menyusun laporan ini.

> Laporan ini menggunakan batch terbaru `controller_comparison_*_bg_20261208`. Angka pada [laporan sementara lama](LAPORAN_HASIL_SEMENTARA.md) berasal dari dataset dan desain berbeda; jangan gabungkan angka tersebut dengan hasil di sini.

## 1. Latar Belakang dan Tujuan

Link jaringan yang terus aktif mengonsumsi energi meskipun trafik tidak memerlukan seluruh kapasitas jalur. Salah satu pendekatan penghematan adalah mengonsolidasikan trafik ke sebagian jalur, menidurkan link yang tidak diperlukan, lalu membangunkannya ketika beban meningkat.

Proyek ini membandingkan tiga cara mengelola link pada topologi edge:

1. **Always-On**, seluruh link selalu aktif.
2. **Central Greedy**, satu controller SDN terpusat memilih link berutilisasi rendah untuk ditidurkan.
3. **Micro-Agent**, satu agen lokal per edge menggunakan policy Q-learning beku yang dibatasi guardrail.

Pertanyaan utama laporan ini adalah: **dalam topologi dan model energi yang diuji, apakah mode Micro-Agent menghemat energi lebih banyak daripada Central Greedy dan Always-On?** Pertanyaan terkaitnya adalah bagaimana penghematan berubah di bawah profil trafik berbeda dan apa dampaknya pada latency, packet drop, serta kestabilan link.

Energi yang dilaporkan merupakan **energi virtual dari model status link**, bukan pembacaan watt pada perangkat fisik. Karena itu, kesimpulan dibatasi pada implementasi, topologi emulasi, trace, dan model daya proyek.

## 2. Dasar Teori

### 2.1 Energi dan penghematan

Energi link dihitung dari daya pada setiap status dikalikan durasi status tersebut:

\[
E = \sum_{l \in L}\sum_{s \in S} P_s T_{l,s}
\]

Model proyek menggunakan 10 W untuk link aktif dan 0,5 W untuk link sleep. Status waking dihitung sebagai aktif, yaitu 10 W. Penghematan relatif terhadap Always-On dihitung sebagai:

\[
R_E = 1 - \frac{E_{mode}}{E_{Always-On}}
\]

Metrik ini menyatakan pengurangan energi menurut model virtual. Ia tidak mengukur efisiensi daya perangkat jaringan nyata.

### 2.2 SDN terpusat dan Central Greedy

Pada pendekatan SDN, controller terpusat membaca statistik port OpenFlow dan mengirim perubahan aturan forwarding. Central Greedy di proyek ini memakai ambang utilisasi: link berutilisasi rendah dapat ditidurkan jika proyeksi beban link tersisa masih di bawah ambang bawah 20%; link dibangunkan saat utilisasi rata-rata link aktif melewati ambang atas 80%. Interval kontrol eksperimen diskalakan menjadi sekitar 193 detik untuk jendela ukur 540 detik.

### 2.3 Micro-Agent dan Q-learning

Q-learning memperbarui nilai aksi melalui:

\[
Q(s,a) \leftarrow Q(s,a) + \alpha\left[r + \gamma \max_{a'}Q(s',a') - Q(s,a)\right]
\]

Implementasi memakai 72 state (4 bin utilisasi × 3 bin antrean × 2 kondisi backup × 3 tren trafik) dan tiga aksi: `keep`, `sleep`, dan `wake`. Policy dievaluasi dengan Q-table yang dibekukan dan epsilon 0. Tabel yang tercatat di `results/q_table.json` memiliki metadata 300 episode pelatihan, 120 langkah per episode, seed 71, dan burst training low/medium/high.

Reward simulator meminimalkan gabungan energi, overflow, delay antrean, dan toggle:

\[
r = -1.0E_{norm} - 10.0D_{norm} - 3.0L_{norm} - 0.5T
\]

dengan bobot sesuai `experiments/qlearning.json`.

Guardrail tetap membatasi aksi policy: antrean di atas 70% kapasitas meminta wake; controller tidak boleh menidurkan link tanpa jalur cadangan; hold-down mencegah toggle terlalu cepat; dan koordinator loopback membatasi maksimal dua link tidur pada setiap edge sehingga setidaknya dua jalur edge-core tetap aktif. Karena itu, hasil Micro-Agent adalah hasil gabungan Q-table, kontrol lokal, kooperasi, dan guardrail.

### 2.4 Metrik QoS dan validitas

P99 latency dan packet drop menggambarkan biaya QoS dari penghematan energi. Pada random stress, P99 ditetapkan sebagai metrik informasional: P99 tinggi tetap dicatat dan tidak membatalkan run. Validitas teknis diperiksa secara terpisah melalui kelengkapan replay, audit retry UDP, client error, CPU, dan telemetri.

## 3. Metodologi

### 3.1 Testbed dan lingkungan eksekusi

Topologi berisi empat edge switch, empat core switch, empat client container, dan 16 link edge-core. Setiap edge terhubung ke semua core. Link edge-core menggunakan HTB 10 Mbps dan ukuran antrean maksimum sekitar 100 paket. Forwarding memakai OpenFlow 1.3, group table `select`, serta flow dan ARP statis. Klien menjalankan iperf3 3.7 di container.

Run utama tercatat pada profil host Ubuntu 24.04.5, kernel 7.0.0-43-generic, Python 3.12.3, OVS 3.3.9, Docker 29.1.3, Mininet 2.3.0, dan ComNetsEmu 0.2.0 di virtualenv. Ini berbeda dari spesifikasi awal Ubuntu 20.04/Python 3.8/OVS 2.13.8. Source dibuat dengan kompatibilitas Python 3.8 sebagai sasaran, tetapi eksekusi pada profil Python 3.8 tersebut belum dibuktikan oleh batch ini.

### 3.2 Batch trafik standar

- Mode: Always-On, Central Greedy, Micro-Agent.
- Profil: low, medium, high; 10 seed berpasangan per profil.
- Total: 3 mode × 3 profil × 10 repetisi = **90 run**.
- Durasi setiap run: 600 detik, dengan warm-up 60 detik dan pengukuran 540 detik.
- Profil low/medium/high membedakan tingkat variasi dan spike pada trace diurnal: sigma lognormal 0,05/0,20/0,40 dan probabilitas spike 1%/4%/8%; trafik setiap pasangan OD dibatasi 2 Mbps.

### 3.3 Batch random stress

- Mode: Always-On, Central Greedy, Micro-Agent.
- Main: 10 seed berpasangan per mode, yaitu **30 kombinasi valid**.
- Durasi setiap run: 600 detik, warm-up 60 detik, lalu tiga band terukur masing-masing 180 detik: low, medium, high.
- Target generator per edge: 5/7/9 Mbps untuk low/medium/high, dengan noise lognormal dan spike bounded; batas edge 10,5 Mbps dan batas OD 5 Mbps.
- P99 dipertahankan sebagai hasil, bukan syarat pembatalan run.

### 3.4 Pengumpulan dan analisis data

Runner mengumpulkan throughput, replay lateness, packet drop, P99 ping, CPU, antrean qdisc, aksi policy, state link, dan statistik port OpenFlow. Energi dihitung dari log transisi status. Hasil standar diringkas dengan rata-rata dan CI 95%; Micro-Agent vs Central Greedy dibandingkan memakai paired t-test per profil. Untuk random stress digunakan 10 seed berpasangan, CI 95%, serta uji Wilcoxon signed-rank eksak untuk selisih penghematan energi Micro-Agent–Central Greedy.

Run yang terkena retry setup UDP tidak dipakai sebagai sampel valid karena retry menggeser trafik dari detik jadwalnya. Retry dan hasil invalid tetap disimpan dalam audit trail.

## 4. Implementasi

Komponen utama yang digunakan:

- `topo/gate1_topology.py`, `topo/link_manager.py`: topologi, group table, dan transisi link.
- `energy/model.py`, `energy/config.json`: integrasi energi virtual 10 W/0,5 W.
- `traffic/generate_trace.py`, `traffic/replayer.py`: trace matriks OD dan replay UDP di container.
- `baselines/always_on.py`, `baselines/central_greedy.py`: baseline.
- `agent/qpolicy.py`, `agent/q_controller.py`, `agent/guardrail.py`, `agent/coop.py`: policy, monitor, guardrail, dan kooperasi agent.
- `experiments/run_experiment.py`: batch standar.
- `experiments/random_stress_study/run_study.py`, `analyze_study.py`, `run_remaining.py`: batch random stress, retry terpilih, audit, dan analisis per band.

Saat sleep, bucket group OpenFlow ditarik terlebih dahulu, sistem memberi waktu drain 0,1 detik, lalu kedua ujung veth dimatikan. Saat wake, kedua ujung dinyalakan, status waking dihitung aktif, sistem menunggu 0,75 detik, lalu bucket dipasang kembali. Micro-Agent melakukan kontrol lokal setiap detik. Central Greedy menggunakan kontrol periodik yang lebih jarang.

Q-table dilatih di simulator antrean/energi ringan dengan alpha 0,1, gamma 0,9, 300 episode, 120 langkah per episode, dan reward yang memberi bobot pada energi, drop, delay, dan toggle. Pada eksperimen, tabel dibekukan dengan epsilon 0; tidak ada pembelajaran online selama replay. Ada perbedaan konfigurasi yang perlu dicatat: `experiments/qlearning.json` mencantumkan hold-down 30 detik, tetapi pretraining `agent/simulator.py` memakai hold-down 3 detik hard-coded; guardrail runtime menggunakan 30 detik. Karena itu, Q-table dilatih pada dinamika toggle yang lebih cepat daripada yang dipakai saat evaluasi.

## 5. Analisis Data Hasil

### 5.1 Audit kelengkapan dan validitas

| Dataset | Desain | Hasil audit |
|---|---:|---|
| Standar | 90 kombinasi | 90 valid; 0 invalid; tidak ada duplikasi, mismatch seed, atau grup mode yang tidak lengkap |
| Random stress | 30 kombinasi | 30 valid; 10 seed lengkap berpasangan; cakupan telemetri per-link lulus untuk 30 run |

`run_metrics.csv` random stress berisi 46 percobaan fisik karena retry: 30 run valid dan 16 percobaan invalid. Audit mencatat 20 retryable UDP setup attempts; semua 30 run terpilih lulus `random_stress_run_audit.csv` dan tidak memiliki client error yang belum pulih. Pada tiap run valid ada 6480/6480 baris trafik terukur, 720/720 warm-up, dan sedikitnya 2624 sampel latency. Tiap band pada tiap run memiliki 2160/2160 sampel dan nol client error. Hasil invalid tidak dihitung pada angka berikut.

### 5.2 Hasil batch standar

Penghematan energi relatif terhadap Always-On; angka dalam kurung adalah CI 95% untuk mean penghematan. P99 adalah mean P99 dari 10 run.

| Profil | Metode | Penghematan energi (CI 95%) | P99 (ms) | Drop / overflow qdisc | Flapping rata-rata |
|---|---|---:|---:|---:|---:|
| Low | Always-On | 0% | 0,1316 | 0 / 0 | 0 |
| Low | Central Greedy | 22,929% (21,620–24,238%) | 0,2481 | 0 / 0 | 7,7 |
| Low | Micro-Agent | 47,389% (47,387–47,390%) | 0,2607 | 0 / 0 | 8,0 |
| Medium | Always-On | 0% | 0,1135 | 0 / 0 | 0 |
| Medium | Central Greedy | 24,068% (24,065–24,071%) | 0,2449 | 0 / 0 | 8,0 |
| Medium | Micro-Agent | 47,391% (47,390–47,392%) | 0,2687 | 0 / 0 | 8,0 |
| High | Always-On | 0% | 0,1064 | 0 / 0 | 0 |
| High | Central Greedy | 24,071% (24,068–24,073%) | 0,2212 | 0 / 0 | 8,0 |
| High | Micro-Agent | 47,385% (47,377–47,393%) | 0,2532 | 0 / 0 | 8,0 |

Paired t-test Micro-Agent vs Central Greedy menunjukkan perbedaan energi pada ketiga profil (low p = 1,16×10⁻¹¹; medium p = 4,69×10⁻³⁵; high p = 2,76×10⁻³¹). Selisih rata-rata penghematan Micro-Agent adalah sekitar 24,46 poin persentase pada low, 23,32 pada medium, dan 23,31 pada high. Uji P99 menghasilkan p = 0,648/0,356/0,078. Nilai tersebut tidak menunjukkan perbedaan P99 yang signifikan pada ambang 0,05, tetapi **tidak membuktikan kedua metode ekuivalen**.

Tidak ada packet drop atau qdisc overflow yang terukur pada batch standar. Antrean juga sangat rendah. Maka batch ini memberi bukti kuat untuk perbandingan energi pada profil standar, tetapi tidak menguji perilaku saat antrean mendekati penuh.

### 5.3 Hasil random stress secara keseluruhan

| Metode | Penghematan energi rata-rata (CI 95%) | P99 rata-rata per-run | Drop rata-rata | Flapping rata-rata |
|---|---:|---:|---:|---:|
| Always-On | 0% | 2,47 ms | 0,000751% | 0 |
| Central Greedy | 16,60% (15,45–17,75%) | 9,48 ms | 0,001315% | 3,8 |
| Micro-Agent | 44,35% (43,04–45,66%) | 30,30 ms | 0,008457% | 66,5 |

Pada 10 pasangan seed, selisih penghematan Micro-Agent minus Central Greedy adalah **27,75 poin persentase** (paired t 95% CI 25,71–29,80). Uji Wilcoxon signed-rank eksak dua sisi menghasilkan **p = 0,00195**; Micro-Agent menghemat lebih banyak pada seluruh 10 seed.

### 5.4 Hasil menurut band random traffic

P99 pada tabel adalah mean dari P99 per run di band terkait, bukan percentile yang dihitung dari penggabungan seluruh sampel.

| Band | Penghematan Central Greedy | Penghematan Micro-Agent | P99 Always-On / Central / Micro-Agent (ms) | Drop Micro-Agent |
|---|---:|---:|---:|---:|
| Low | 5,94% | 47,17% | 0,23 / 0,21 / 0,41 | 0,00000% |
| Medium | 21,30% | 45,50% | 0,40 / 4,01 / 24,86 | 0,00083% |
| High | 22,56% | 40,38% | 17,36 / 35,27 / 57,16 | 0,01955% |

Selisih penghematan Micro-Agent terhadap Central Greedy positif pada seluruh seed di setiap band: 41,23 poin low (95% CI 41,22–41,24), 24,21 medium (21,92–26,50), dan 17,81 high (13,16–22,46). Daya model rata-rata Micro-Agent naik dari 84,53 W pada low menjadi 87,19 W pada medium dan 95,40 W pada high. Penghematan menurun saat beban meningkat, konsisten dengan lebih banyak link digunakan pada band yang lebih berat.

### 5.5 QoS, retry, dan keterbatasan diagnostik policy

P99 tidak menggugurkan run, tetapi menunjukkan trade-off yang jelas. Mean P99 Micro-Agent jauh di atas Always-On dan Central Greedy, khususnya pada band medium/high. Batas relatif 10% pada konfigurasi setara sekitar 0,247 ms karena mean P99 Always-On 2,471 ms; kenaikan P99 CI atas Central Greedy dan Micro-Agent masing-masing sekitar 13,33 ms dan 46,98 ms. Batas ini terlampaui. Sebaliknya, kenaikan drop CI atas berada di bawah margin absolut 0,001 (0,1%). Jadi kesimpulan yang tepat adalah penghematan energi dengan biaya latency/drop yang terukur, bukan pemenuhan P99.

`random_stress_audit.json` menulis `qos.pass=false` karena margin P99 10% terlampaui. Flag itu bukan status validitas run: semua run yang dianalisis tetap lulus audit teknis. Sesuai konfigurasi `p99_is_informational=true`, P99 dilaporkan sebagai hasil informasional yang menunjukkan latency memburuk; kenaikan drop tetap di bawah margin yang ditentukan.

Q-diagnostic `raw_vs_greedy_diff_pct` bernilai 0%. Dalam implementasi, evaluasi epsilon 0 membuat `QPolicy.choose()` menggunakan argmax Q-table yang sama dengan `QPolicy.greedy()`. Karena itu, angka ini **tidak membandingkan Q-learning dengan controller Central Greedy**. Di random stress, guardrail meng-override rata-rata 67,3% langkah policy; `no_active_backup` adalah alasan override paling sering. Q-table juga dilatih dengan hold-down 3 detik, sedangkan runtime memakai 30 detik. Q-table benar-benar dipakai dan tidak datar, tetapi hasil energi harus diatribusikan ke keseluruhan mode Micro-Agent (Q-table + kontrol lokal + guardrail + kooperasi), bukan ke Q-learning secara terisolasi.

## 6. Kesimpulan dan Rekomendasi

### 6.1 Kesimpulan

1. **Micro-Agent lebih hemat energi menurut model virtual** daripada Always-On dan Central Greedy pada batch standar maupun random stress yang telah lengkap.
2. Pada batch standar, Micro-Agent menghemat sekitar 47,39% terhadap Always-On, dibanding 22,93–24,07% untuk Central Greedy.
3. Pada random stress, Micro-Agent menghemat rata-rata 44,35%, dibanding 16,60% untuk Central Greedy. Keunggulan berpasangan 27,75 poin persentase konsisten pada 10 seed dan penghematan Micro-Agent tetap lebih tinggi pada band low, medium, dan high.
4. Random stress menunjukkan trade-off QoS: P99 dan drop Micro-Agent meningkat terutama pada band high, sementara jumlah link flapping Micro-Agent tinggi pada keseluruhan run. Hasil tidak mendukung klaim bahwa QoS P99 tetap setara.
5. Data mendukung keunggulan **mode Micro-Agent yang diimplementasikan** pada energi virtual; data ini tidak mengisolasi kontribusi algoritma Q-learning dari guardrail dan kontrol lokal. Energi juga belum diukur pada hardware fisik.

### 6.2 Rekomendasi pelaporan

1. Sajikan klaim utama sebagai: **“Pada topologi emulasi 4×4 dan model daya virtual yang diuji, Micro-Agent mengurangi energi model lebih banyak daripada Central Greedy dan Always-On, dengan trade-off P99, drop, dan flapping pada random stress.”**
2. Tampilkan hasil standar dan random stress secara terpisah. Jangan gabungkan dengan pilot atau batch lama yang memakai desain dan kode berbeda.
3. Sertakan batasan model energi dan perbedaan lingkungan Ubuntu 24.04 dari target awal Ubuntu 20.04.
4. Saat memakai artefak random stress, filter run menggunakan `random_stress_run_audit.csv`; file per-band/per-link juga memuat baris percobaan invalid yang disimpan untuk audit.
5. Untuk memperjelas bukti Q-learning pada iterasi berikutnya, bandingkan aksi policy dengan keputusan Central Greedy yang sebenarnya, samakan hold-down pretraining dan runtime, serta pisahkan flag P99 informasional dari gate packet drop dalam ringkasan analisis.

### Artefak hasil

- Batch standar: `results/controller_comparison_standard_bg_20261208/`
- Audit dan ringkasan CI standar: `results/controller_comparison_standard_bg_20261208/analysis/summary_ci95.csv`, `paired_ttest_c_vs_b.csv`, dan `input_audit.csv`
- Batch random: `results/controller_comparison_random_bg_20261208/`
- Audit random: `random_stress_audit.json` dan `random_stress_run_audit.csv`
- Hasil per band dan per link: `random_stress_per_band.csv` dan `random_stress_per_link.csv`
- Ringkasan audit sebelumnya: [random_stress_final_audit.md](../analysis/random_stress_final_audit.md)
