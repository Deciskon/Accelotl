// lifetime.C: energy in the plate and the muon lifetime, from examples/minimal
//   cd examples/minimal/results/minimal && root -l ../../lifetime.C
void lifetime() {
  ROOT::RDataFrame edep("DetectorOutput", "DetectorOutput.root");
  // energy deposited per event in the plate (Edep is in keV)
  auto plate = edep.Define("det", "std::string(DetName.data())").Filter("det == \"plate\"");
  std::map<int, double> sum;
  plate.Foreach([&](int ev, double e) { sum[ev] += e; }, {"EventID", "Edep"});
  TH1D hE("hE", "energy in the plate;E_{dep} per event [MeV];events", 120, 0, 12);
  for (auto& [ev, e] : sum) hE.Fill(e / 1000.);

  TCanvas c("c", "", 1000, 450);
  c.Divide(2, 1);
  ROOT::RDataFrame decays("DecayOutput", "DetectorOutput.root");
  auto hT = decays.Filter("ParticleID == -13")
                  .Histo1D({"hT", "mu+ decays;decay time [#mus];decays", 50, 0, 15}, "Time,us");
  c.cd(2);
  auto fit = hT->Fit("expo", "SQ");
  double tau = -1 / fit->Parameter(1), dtau = fit->ParError(1) / pow(fit->Parameter(1), 2);
  printf("events with energy in the plate: %zu, mean %.3f MeV\n", sum.size(), hE.GetMean());
  printf("muon lifetime: %.3f +- %.3f us (PDG: 2.197 us)\n", tau, dtau);

  c.cd(1); hE.DrawCopy();
  c.cd(2); gPad->SetLogy(); hT->DrawCopy();
  c.SaveAs("lifetime.png");
}
