window.OADashboard = {
  props: ["refreshKey"],
  data() { return { d: null, err: "" }; },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      try { this.d = await OAApi.dashboard(); this.err = ""; }
      catch (e) { this.err = e.message; }
    }
  },
  template: `
  <div class="view-dashboard">
    <h2 class="section-title">化验交割总览</h2>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg err" v-if="integrity && integrity.status === 'drift'">
      出证校验修复口径：{{ integrity.official_on_unsealed }} 张正式品位证挂在未封样矿样上，账实漂移，不得齐套假绿。
    </div>
    <div class="msg ok" v-if="integrity && integrity.status === 'clean'">
      出证校验修复口径：正式品位证 {{ integrity.official_certs_active }} 张，均已封样核验。
    </div>
    <div class="grid-cards" v-if="d">
      <div class="stat" v-for="(v,k) in statMap" :key="k"><div class="k">{{ k }}</div><div class="v">{{ v }}</div></div>
    </div>
    <div class="panel" v-if="d">
      <h3>出证校验 · 账实对账</h3>
      <p class="muted" v-if="integrity">
        口径 {{ integrity.criterion }} · 正式 {{ integrity.official_certs_active }} 张 ·
        已封样核验 {{ integrity.official_certs_sealed }} 张 ·
        未封样漂移 {{ integrity.official_on_unsealed }} 张
      </p>
      <span class="badge" :class="integrity && integrity.status === 'drift' ? 'stub' : ''" v-if="integrity">
        {{ integrity.status === "drift" ? "漂移" : "齐套" }}
      </span>
    </div>
    <div class="panel" v-if="d">
      <h3>业务骨架</h3>
      <p>{{ d.skeleton }}</p>
      <h3>H3 备择写路径</h3>
      <ul><li v-for="(h,i) in d.h3_candidates" :key="i">{{ h }}</li></ul>
      <h3>矿批状态分布</h3>
      <div class="grid-cards">
        <div class="stat" v-for="(v,k) in d.lots_by_status" :key="k">
          <div class="k">{{ k }}</div><div class="v">{{ v }}</div>
        </div>
      </div>
    </div>
  </div>`,
  computed: {
    integrity() { return this.d ? this.d.grade_integrity : null; },
    statMap() {
      if (!this.d) return {};
      const d = this.d;
      return {
        "矿山": d.mines,
        "矿批": d.ore_lots,
        "已封样": d.samples_sealed,
        "待封样": d.samples_draft,
        "正式证": d.official_grade_certs,
        "正式证(已封样核验)": d.official_grade_certs_sealed,
        "未封样漂移证": d.grade_integrity ? d.grade_integrity.official_on_unsealed : 0,
        "扣湿锁定": d.moisture_locked,
        "交割回写": d.settle_posted,
        "发运放行": d.ship_released,
        "在检批次": d.assay_running,
        "开放退样": d.open_rejects,
        "化验台": d.lab_benches,
      };
    },
  },
};
