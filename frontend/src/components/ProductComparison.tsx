import type { ProductCard } from "../types";
import Modal from "./Modal";
import { money, ProductImage } from "./ProductCards";
import { ProductImageCaption } from "./CatalogMedia";
export default function ProductComparison({
  products,
  onClose,
}: {
  products: ProductCard[];
  onClose: () => void;
}) {
  return (
    <Modal title="商品比较" onClose={onClose}>
      <section className="product-comparison">
      <h2>放在一起，选择更清楚。</h2>
      <p className="modal-intro">关注你在意的不同，也给决定留一点空间。</p>
      <p className="comparison-swipe-hint">左右滑动，查看不同商品</p>
      <div className="comparison-scroll" role="region" aria-label="商品参数比较表，可左右滚动" tabIndex={0}>
        <table className="compare-table">
          <thead>
            <tr>
              <th scope="col">你的心选</th>
              {products.map((product) => (
                <th scope="col" key={product.product_id}>
                  <ProductImage product={product} />
                  <strong>{product.title}</strong>
                  <small className="comparison-image-caption"><ProductImageCaption product={product} /></small>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">商品价</th>
              {products.map((p) => (
                <td key={p.product_id}>
                  <span className="compare-price">
                    {money(p.price_major, p.currency)}
                  </span>
                </td>
              ))}
            </tr>
            <tr>
              <th scope="row">报价规格</th>
              {products.map((p) => (
                <td key={p.product_id}>
                  {p.skus.find((sku) => sku.sku_id === p.default_sku_id)
                    ?.spec || "目录默认规格"}
                </td>
              ))}
            </tr>
            <tr>
              <th scope="row">分类</th>
              {products.map((p) => (
                <td key={p.product_id}>{p.category}</td>
              ))}
            </tr>
            <tr>
              <th scope="row">商品特点</th>
              {products.map((p) => (
                <td key={p.product_id}>
                  {p.highlights.slice(0, 3).join("；") || "目录未提供"}
                </td>
              ))}
            </tr>
            <tr>
              <th scope="row">可选规格</th>
              {products.map((p) => (
                <td key={p.product_id}>
                  {p.skus.map((s) => s.spec).join(" / ") || "目录未提供"}
                </td>
              ))}
            </tr>
            <tr>
              <th scope="row">商品评分</th>
              {products.map((p) => (
                <td key={p.product_id}>
                  {p.rating_summary
                    ? `★ ${p.rating_summary.average.toFixed(1)}（${p.rating_summary.review_count} 条${p.rating_is_live ? "" : " · 样例"}）`
                    : "未提供"}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
      <p className="drawer-note comparison-note">
        基于当前查看的目录快照比较。不同规格、配送地区与币种可能影响最终价格；未提供的信息不做推断。
      </p>
      </section>
    </Modal>
  );
}
