<!-- part:background -->
## 1 Background

In molecular property prediction, the compounds available for training can greatly outnumber the compounds with reliable measurements. Under a tight assay budget, a useful model must learn from the few labels that describe the endpoint of interest. Supervised message-passing models offer a way to use molecular structure in this setting [2]. Their predictions are built from neighbourhoods within the molecule, so the representation depends on which structural information the encoder can pass between atoms. Pretraining adds a second source of information. A model can learn from a pool of molecules before observing the labels for the target task [3, 4].

The practical constraint then shifts to how the pool is used. Contrastive pretraining can improve property prediction relative to supervised baselines, but scanning the full pool makes the number of forward passes grow with corpus size [4]. An assay budget therefore describes only part of the resource constraint. To evaluate pretraining for a low-label task, we also need to ask how much of the unlabelled corpus is needed to obtain the reported downstream performance. The following comparison considers how to encode a molecular graph, what to learn during pretraining, and which examples to use.
<!-- /part:background -->

<!-- part:related_work -->
## 2 Related Work

Encoder design determines what information can be extracted from a molecule. Localized spectral propagation [1] and the molecular message-passing framework [2] both limit a single update to a neighbourhood. Additional layers can extend the receptive field in the spectral model, while the message-passing framework describes the same locality constraint in terms of its neighbourhood radius. SchNet supplies a different structural prior through continuous filters and invariant molecular representations, and trains from scratch for each task [8]. These studies clarify what an encoder can represent under different structural assumptions. Their results address different tasks and evaluation settings, so they do not establish a common ranking of the encoders. For the present question, their contribution is to separate the choice of representation from the choice of which examples to feed into pretraining.

Work on pretraining objectives instead asks what supervision can be extracted from unlabelled graphs. Combining node- and graph-level objectives can help avoid cases in which naive pretraining hurts downstream performance [3]. MolCLR learns from pairs of augmented molecular graphs, while InfoGraph learns from dependence between whole-graph and substructure representations [4, 5]. These routes differ in where the training signal comes from. They can be compared on that dimension even when their benchmark results are not directly comparable. Corpus usage is a separate issue. The graph pretraining study uses one fixed pool [3], MolCLR scans its full pool [4], and the large-scale graph transformer study does not test whether fewer molecules would suffice [6]. Together, these settings motivate evaluating corpus size while holding the downstream task fixed.

Selection studies make the corpus question more concrete, but the point of selection differs across studies. In image active learning, coverage in a representation space guides the choice of samples to label [7]. In label-scarce molecular pretraining, expected informativeness for the downstream task guides the choice of molecules to pretrain on, with gains of up to 8.6% relative to random pretraining [9]. The first evaluates a coverage-driven selection rule in image tasks. The second tests a selection rule for molecular pretraining and leaves corpus cost outside its objective [9]. A scaling study varies a different quantity: the size of an uncurated molecular corpus [10]. Its results describe how error changes with size for that corpus, leaving open what can be achieved by a curated subset of the same pool.
<!-- /part:related_work -->

<!-- part:gap -->
## 3 Research Gap

The studies address different parts of the same resource decision. Full-pool contrastive training links corpus size to training work [4], while the label-aware selection study reports downstream gains without modelling corpus cost [9]. The scaling study varies the size of an uncurated pool, so its results do not establish the cost or performance of a curated subset [10]. On the evidence reviewed here, we argue that the relevant test is whether a selection rule can reduce pretraining cost while retaining or improving predictive performance under the same downstream label budget. This paper tests that question by selecting a coverage-based subset in a fixed spectral embedding before pretraining and by evaluating predictive performance and pretraining cost in the same low-label setting.
<!-- /part:gap -->

<!-- part:contributions -->
## 4 Contributions

- **A method for selecting the pretraining corpus.** We embed the unlabelled molecules, select a coreset with a greedy coverage score, and use that subset for masked atom and bond prediction (Section 3, Fig. 1). Because selection precedes pretraining, the amount of unlabelled data passed to the encoder is an explicit budget.
- **Performance and cost under limited labelling.** At 100 labels per dataset, the pipeline improves accuracy by 11.3% over the strongest self-supervised baseline, as reported in the abstract. Table 1 reports the per-dataset accuracy comparison. Pretraining cost falls by 62.4%, from 41 GPU-hours to 15.4 GPU-hours (Table 3).
- **An ablation of the selection rule.** Removing the coverage score and selecting uniformly drops accuracy by 6.8%, while removing masked bond prediction costs only 1.4% (Table 2). The reported ablation shows a larger drop for the change to the selection rule.
- **Sensitivity to the coreset budget.** In the budget sweep, the reported performance gap narrows to 3.1% at a 20% budget (Fig. 2). This records how the observed advantage changes as more of the unlabelled pool is used.

The experiments concern molecular property prediction with an available unlabelled pool and a small label budget. The method uses a coverage score, and its justification here comes from the reported results and ablations. The evaluation includes a proprietary kinase panel and provides evidence for the tasks and budgets studied.
<!-- /part:contributions -->
