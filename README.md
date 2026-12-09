# Navigasi Deliverables

Folder ini berisi salinan laporan dan artefak utama hasil percobaan. Struktur `docs/`, `analysis/`, dan `results/` mempertahankan pengelompokan file dari direktori proyek. File sumber tidak dipindahkan.

Daftar kode dan konfigurasi di bawah dipilih untuk menjelaskan batch final tiga metode. Folder ini bukan salinan penuh repositori untuk menjalankan eksperimen secara mandiri; eksekusi ulang tetap menggunakan repositori proyek lengkap dan lingkungan ComNetsEmu.

## Urutan membaca

1. Baca [laporan hasil final](docs/LAPORAN_HASIL_FINAL.md) untuk tujuan, metode, hasil, batasan, dan kesimpulan proyek.
2. Baca [audit final random stress](analysis/random_stress_final_audit.md) untuk rincian pemeriksaan kelayakan batch random traffic.
3. Gunakan tabel ringkasan, audit, manifest, serta grafik di bawah untuk menelusuri angka dan bukti pendukung.

## Dokumen dan model pembelajaran

| File | Deskripsi |
|---|---|
| [Laporan hasil final](docs/LAPORAN_HASIL_FINAL.md) | Laporan utama proyek: latar belakang dan tujuan, dasar teori, metodologi, implementasi, analisis hasil, kesimpulan, dan rekomendasi. |
| [Audit final random stress](analysis/random_stress_final_audit.md) | Catatan audit kelayakan dan konsistensi hasil percobaan random stress. |
| [Q-table](results/q_table.json) | Nilai Q yang tersimpan untuk state dan aksi pada policy micro-agent. |
| [Learning curve](results/learning_curve.csv) | Reward per episode selama proses pembelajaran Q-learning. |

## Percobaan pada tiga kondisi traffic terukur

Direktori [standard batch](results/controller_comparison_standard_bg_20261208/) memuat perbandingan Always-On, Central Greedy, dan Micro-Agent pada traffic terukur.

| File | Deskripsi |
|---|---|
| [Manifest run](results/controller_comparison_standard_bg_20261208/run_manifest.csv) | Daftar run standard beserta konfigurasi, seed, mode, dan status run. |
| [Metrik run](results/controller_comparison_standard_bg_20261208/run_metrics.csv) | Metrik hasil per run untuk analisis energi, performa traffic, QoS, dan perilaku link. |
| [Audit input](results/controller_comparison_standard_bg_20261208/analysis/input_audit.csv) | Pemeriksaan jumlah dan kelengkapan baris data yang dipakai dalam analisis standard. |
| [Ringkasan dan CI 95%](results/controller_comparison_standard_bg_20261208/analysis/summary_ci95.csv) | Ringkasan metrik per kelompok, termasuk rata-rata dan interval kepercayaan 95%. |
| [Uji berpasangan Central vs Micro-Agent](results/controller_comparison_standard_bg_20261208/analysis/paired_ttest_c_vs_b.csv) | Hasil uji t berpasangan untuk membandingkan Central Greedy dan Micro-Agent. |
| [Diagnostik Q-learning](results/controller_comparison_standard_bg_20261208/analysis/q_diagnostics_summary.csv) | Ringkasan diagnostik aksi dan perilaku policy Q-learning. |
| [Kecocokan aksi berpasangan](results/controller_comparison_standard_bg_20261208/analysis/paired_policy_actions.csv) | Cakupan pasangan siklus dan persentase kesepakatan aksi pada data policy. |
| [Energi vs P99](results/controller_comparison_standard_bg_20261208/analysis/energy_vs_p99.png) | Grafik trade-off energi dan latency P99 untuk batch standard. |
| [Time series run](results/controller_comparison_standard_bg_20261208/analysis/run_timeseries.png) | Grafik perubahan link aktif, daya, dan antrean selama run contoh. |
| [Drop dan flapping](results/controller_comparison_standard_bg_20261208/analysis/drops_flapping.png) | Grafik perbandingan packet drop dan link flapping antar-mode. |
| [Kurva Q-learning](results/controller_comparison_standard_bg_20261208/analysis/q_learning_curve.png) | Visualisasi reward pembelajaran per episode. |

## Percobaan random stress

Direktori [random stress batch](results/controller_comparison_random_bg_20261208/) memuat hasil pada traffic acak low, medium, dan high.

| File | Deskripsi |
|---|---|
| [Manifest run](results/controller_comparison_random_bg_20261208/run_manifest.csv) | Daftar run random stress dengan mode, seed, konfigurasi, dan status. |
| [Metrik run](results/controller_comparison_random_bg_20261208/run_metrics.csv) | Metrik agregat per run untuk membandingkan konsumsi energi dan hasil QoS. |
| [Konfigurasi Gate 7](results/controller_comparison_random_bg_20261208/gate7_config.json) | Konfigurasi batch random stress yang digunakan pada tahap Gate 7. |
| [Snapshot konfigurasi studi](results/controller_comparison_random_bg_20261208/study_config_snapshot.json) | Snapshot parameter studi untuk merekam kondisi eksperimen yang dijalankan. |
| [Audit random stress](results/controller_comparison_random_bg_20261208/random_stress_audit.json) | Ringkasan mesin audit atas kelengkapan desain dan validitas hasil random stress. |
| [Audit per run](results/controller_comparison_random_bg_20261208/random_stress_run_audit.csv) | Status audit setiap percobaan, termasuk catatan attempt invalid dan retry. |
| [Hasil per tingkat traffic](results/controller_comparison_random_bg_20261208/random_stress_per_band.csv) | Metrik hasil yang dipilah menurut mode dan band traffic low, medium, serta high. |
| [Telemetri per link](results/controller_comparison_random_bg_20261208/random_stress_per_link.csv) | Statistik aktivitas, utilisasi, antrean, dan drop untuk setiap link edge-core. |

## Kode dan konfigurasi yang dipakai batch final

Berkas berikut adalah jalur implementasi yang dipakai untuk menjalankan batch final tiga metode. Kode runner disalin apa adanya dari repositori; pilihan mode eksperimen dibatasi oleh konfigurasi batch.

| File | Peran dalam eksperimen |
|---|---|
| [topo/Dockerfile.client](topo/Dockerfile.client) | Resep image container client yang digunakan testbed. |
| [topo/gate1_topology.py](topo/gate1_topology.py) | Implementasi testbed ComNetsEmu, topologi switch dan host, CLI kontrol, serta pemanggilan komponen kontrol. |
| [topo/link_manager.py](topo/link_manager.py) | Mengelola state link dan operasi sleep/wake yang dipakai metode kontrol. |
| [agent/__init__.py](agent/__init__.py) | Penanda paket Python untuk modul agent. |
| [agent/coop.py](agent/coop.py) | Komunikasi status link antar-agent melalui kanal koordinasi. |
| [agent/guardrail.py](agent/guardrail.py) | Pemeriksaan keselamatan aksi link pada controller micro-agent. |
| [agent/monitor.py](agent/monitor.py) | Membaca utilisasi port dan metrik qdisc untuk controller micro-agent. |
| [agent/q_controller.py](agent/q_controller.py) | Siklus kontrol micro-agent yang menerapkan policy dan guardrail. |
| [agent/qpolicy.py](agent/qpolicy.py) | Representasi state, aksi, dan policy tabular Q-learning. |
| [agent/simulator.py](agent/simulator.py) | Model ringan yang digunakan dalam proses pelatihan Q-learning. |
| [agent/train_q.py](agent/train_q.py) | Proses pelatihan yang menghasilkan Q-table dan kurva pembelajaran. |
| [baselines/always_on.py](baselines/always_on.py) | Konfigurasi forwarding untuk baseline Always-On. |
| [baselines/central_greedy.py](baselines/central_greedy.py) | Controller terpusat Central Greedy yang dibandingkan dalam batch. |
| [energy/config.json](energy/config.json) | Parameter model energi virtual. |
| [energy/model.py](energy/model.py) | Akumulasi energi dari log transisi state link. |
| [traffic/generate_trace.py](traffic/generate_trace.py) | Generator trace traffic untuk kondisi standar. |
| [traffic/replayer.py](traffic/replayer.py) | Replayer traffic dan pengumpulan metrik client pada testbed. |
| [experiments/run_experiment.py](experiments/run_experiment.py) | Runner inti yang menjalankan konfigurasi batch dan menulis manifest serta metrik per run. |
| [experiments/comparison_standard.json](experiments/comparison_standard.json) | Konfigurasi batch standar: tiga metode, tiga tingkat traffic, repetisi, seed, dan durasi. |
| [experiments/qlearning.json](experiments/qlearning.json) | Parameter pelatihan Q-learning untuk policy yang digunakan Micro-Agent. |
| [experiments/launch_comparison_batch.sh](experiments/launch_comparison_batch.sh) | Launcher batch background agar proses tetap berjalan saat sesi SSH terputus. |
| [experiments/run_comparison_batch_root.sh](experiments/run_comparison_batch_root.sh) | Orkestrasi batch standar dan random stress beserta tahap analisisnya. |
| [experiments/random_stress_study/comparison_config.json](experiments/random_stress_study/comparison_config.json) | Konfigurasi final random stress dan parameter traffic low, medium, serta high. |
| [experiments/random_stress_study/generate_trace.py](experiments/random_stress_study/generate_trace.py) | Generator trace random stress berdasarkan seed. |
| [experiments/random_stress_study/run_study.py](experiments/random_stress_study/run_study.py) | Runner utama studi random stress. |
| [experiments/random_stress_study/run_remaining.py](experiments/random_stress_study/run_remaining.py) | Runner untuk melanjutkan run yang belum selesai atau perlu retry. |
| [experiments/random_stress_study/launch_remaining.sh](experiments/random_stress_study/launch_remaining.sh) | Launcher background untuk batch run tersisa. |
| [experiments/random_stress_study/analyze_study.py](experiments/random_stress_study/analyze_study.py) | Analisis dan audit hasil random stress per run, band traffic, dan link. |
| [analysis/analyze_results.py](analysis/analyze_results.py) | Analisis statistik dan pembuatan grafik untuk batch standar. |

## Trace input yang digunakan

Setiap trace adalah matriks demand yang dipakai sebagai input traffic. Trace standar digunakan pada semua metode dengan seed yang sama untuk setiap repetisi; trace random stress juga dipasangkan antar-metode berdasarkan seed.

| File | Deskripsi |
|---|---|
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9701.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9701.json) | Trace standard low, durasi 600 detik, seed 9701. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9702.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9702.json) | Trace standard low, durasi 600 detik, seed 9702. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9703.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9703.json) | Trace standard low, durasi 600 detik, seed 9703. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9704.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9704.json) | Trace standard low, durasi 600 detik, seed 9704. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9705.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9705.json) | Trace standard low, durasi 600 detik, seed 9705. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9706.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9706.json) | Trace standard low, durasi 600 detik, seed 9706. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9707.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9707.json) | Trace standard low, durasi 600 detik, seed 9707. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9708.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9708.json) | Trace standard low, durasi 600 detik, seed 9708. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9709.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9709.json) | Trace standard low, durasi 600 detik, seed 9709. |
| [results/controller_comparison_standard_bg_20261208/low_600s_seed9710.json](results/controller_comparison_standard_bg_20261208/low_600s_seed9710.json) | Trace standard low, durasi 600 detik, seed 9710. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9701.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9701.json) | Trace standard medium, durasi 600 detik, seed 9701. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9702.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9702.json) | Trace standard medium, durasi 600 detik, seed 9702. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9703.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9703.json) | Trace standard medium, durasi 600 detik, seed 9703. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9704.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9704.json) | Trace standard medium, durasi 600 detik, seed 9704. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9705.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9705.json) | Trace standard medium, durasi 600 detik, seed 9705. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9706.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9706.json) | Trace standard medium, durasi 600 detik, seed 9706. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9707.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9707.json) | Trace standard medium, durasi 600 detik, seed 9707. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9708.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9708.json) | Trace standard medium, durasi 600 detik, seed 9708. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9709.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9709.json) | Trace standard medium, durasi 600 detik, seed 9709. |
| [results/controller_comparison_standard_bg_20261208/medium_600s_seed9710.json](results/controller_comparison_standard_bg_20261208/medium_600s_seed9710.json) | Trace standard medium, durasi 600 detik, seed 9710. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9701.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9701.json) | Trace standard high, durasi 600 detik, seed 9701. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9702.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9702.json) | Trace standard high, durasi 600 detik, seed 9702. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9703.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9703.json) | Trace standard high, durasi 600 detik, seed 9703. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9704.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9704.json) | Trace standard high, durasi 600 detik, seed 9704. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9705.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9705.json) | Trace standard high, durasi 600 detik, seed 9705. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9706.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9706.json) | Trace standard high, durasi 600 detik, seed 9706. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9707.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9707.json) | Trace standard high, durasi 600 detik, seed 9707. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9708.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9708.json) | Trace standard high, durasi 600 detik, seed 9708. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9709.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9709.json) | Trace standard high, durasi 600 detik, seed 9709. |
| [results/controller_comparison_standard_bg_20261208/high_600s_seed9710.json](results/controller_comparison_standard_bg_20261208/high_600s_seed9710.json) | Trace standard high, durasi 600 detik, seed 9710. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9901.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9901.json) | Trace random stress 600 detik, seed 9901; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9902.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9902.json) | Trace random stress 600 detik, seed 9902; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9903.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9903.json) | Trace random stress 600 detik, seed 9903; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9904.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9904.json) | Trace random stress 600 detik, seed 9904; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9905.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9905.json) | Trace random stress 600 detik, seed 9905; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9906.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9906.json) | Trace random stress 600 detik, seed 9906; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9907.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9907.json) | Trace random stress 600 detik, seed 9907; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9908.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9908.json) | Trace random stress 600 detik, seed 9908; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9909.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9909.json) | Trace random stress 600 detik, seed 9909; mencakup traffic low, medium, dan high. |
| [results/controller_comparison_random_bg_20261208/random_stress_600s_seed9910.json](results/controller_comparison_random_bg_20261208/random_stress_600s_seed9910.json) | Trace random stress 600 detik, seed 9910; mencakup traffic low, medium, dan high. |
